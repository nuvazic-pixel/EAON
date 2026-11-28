"""Bounded, explicit SQLite fact ledger with deterministic conflict resolution.

Facts are immutable versions. A superseding version suppresses its predecessor
from its valid_from onward, even after the successor expires. Time intervals are
half open. Higher trust wins; different values at equal highest trust conflict.

Privacy deletion deliberately closes over logical keys AND shared raw sources:
all versions of the key, their sources, and any keys linked to those sources are
scrubbed together. Only identifiers, timestamps and hashes survive. No persistent
search index exists. Tombstones prevent reuse of deleted source IDs, URI hashes
or content digests within the same owner/project. This is relational deletion,
not semantic redaction of unrelated sources or other applications' stores.

secure_delete=ON and DELETE journals reduce SQLite remnants. They cannot promise
physical erasure from SSDs, OS caches, old copies or backups. No backups or other
stores are removed. Caller IDs must be opaque metadata, never private content.
"""
from __future__ import annotations

from contextlib import contextmanager
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from hashlib import sha256
import json
from pathlib import Path
import re
import sqlite3
from typing import Any
from uuid import uuid4


MAX_SOURCES = 1_000
MAX_FACTS = 3_000
MAX_EVENTS = 10_000
MAX_SOURCE_TEXT = 100_000
MAX_VALUE_JSON = 20_000
SCHEMA = "eaon.memory-ledger.v1"
_ID = re.compile(r"[A-Za-z0-9_.:@-]{1,200}\Z")


class LedgerError(ValueError):
    """A caller-contract error, identified by a non-sensitive stable code."""

    def __init__(self, code: str):
        self.code = code
        super().__init__(code)


class LedgerIntegrityError(RuntimeError):
    """The existing file no longer satisfies the ledger contract."""


def _hash(text: str) -> str:
    return sha256(text.encode("utf-8")).hexdigest()


def _identifier(value: str) -> str:
    if type(value) is not str or _ID.fullmatch(value) is None:
        raise LedgerError("invalid_identifier")
    return value


def _text(value: str, limit: int, code: str) -> str:
    if type(value) is not str or not value.strip() or len(value) > limit or "\x00" in value:
        raise LedgerError(code)
    try:
        value.encode("utf-8")
    except UnicodeError:
        raise LedgerError(code) from None
    return value


def _stamp(value: str | datetime | None = None) -> str:
    try:
        parsed = datetime.now(timezone.utc) if value is None else (
            datetime.fromisoformat(value) if isinstance(value, str) else value
        )
        if not isinstance(parsed, datetime) or parsed.tzinfo is None or parsed.utcoffset() is None:
            raise ValueError
        return parsed.astimezone(timezone.utc).isoformat(timespec="microseconds")
    except (ValueError, TypeError, OverflowError):
        raise LedgerError("timezone_aware_timestamp_required") from None


def _json(value: Any) -> str:
    try:
        encoded = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)
        encoded.encode("utf-8")
    except (ValueError, TypeError, RecursionError):
        raise LedgerError("invalid_json_value") from None
    if len(encoded) > MAX_VALUE_JSON:
        raise LedgerError("value_too_large")
    return encoded


@dataclass(frozen=True)
class SourceRecord:
    source_id: str
    owner_id: str
    project_id: str
    uri: str
    text: str
    sha256: str

    def __post_init__(self):
        for item in (self.source_id, self.owner_id, self.project_id):
            _identifier(item)
        _text(self.uri, 2_000, "invalid_source_uri")
        _text(self.text, MAX_SOURCE_TEXT, "invalid_source_text")
        if self.sha256 != _hash(self.text):
            raise LedgerError("source_digest_mismatch")

    def to_dict(self) -> dict:
        return asdict(self)


@dataclass(frozen=True)
class FactRecord:
    fact_id: str
    owner_id: str
    project_id: str
    key: str
    value: Any
    source_id: str
    valid_from: str | datetime
    valid_to: str | datetime | None = None
    trust_rank: int = 0
    deleted: bool = False
    supersedes: str | None = None

    def __post_init__(self):
        for item in (self.fact_id, self.owner_id, self.project_id, self.source_id):
            _identifier(item)
        _text(self.key, 500, "invalid_fact_key")
        _json(self.value)
        if type(self.trust_rank) is not int or not 0 <= self.trust_rank <= 100:
            raise LedgerError("invalid_trust_rank")
        if type(self.deleted) is not bool:
            raise LedgerError("invalid_deleted_flag")
        if self.supersedes is not None:
            _identifier(self.supersedes)
        start = _stamp(self.valid_from)
        end = _stamp(self.valid_to) if self.valid_to is not None else None
        if end is not None and end <= start:
            raise LedgerError("invalid_validity_interval")
        object.__setattr__(self, "valid_from", start)
        object.__setattr__(self, "valid_to", end)

    def to_dict(self) -> dict:
        return asdict(self)


_DDL = """
CREATE TABLE metadata (schema TEXT NOT NULL);
INSERT INTO metadata VALUES ('eaon.memory-ledger.v1');
CREATE TABLE scopes (
 owner_id TEXT NOT NULL, project_id TEXT NOT NULL, revision INTEGER NOT NULL,
 PRIMARY KEY(owner_id, project_id)
);
CREATE TABLE sources (
 owner_id TEXT NOT NULL, project_id TEXT NOT NULL, source_id TEXT NOT NULL,
 uri TEXT, text TEXT, sha256 TEXT NOT NULL, uri_sha256 TEXT NOT NULL,
 deleted INTEGER NOT NULL DEFAULT 0 CHECK(deleted IN (0,1)),
 PRIMARY KEY(owner_id, project_id, source_id)
);
CREATE TABLE facts (
 owner_id TEXT NOT NULL, project_id TEXT NOT NULL, fact_id TEXT NOT NULL,
 key TEXT, key_sha256 TEXT NOT NULL, value_json TEXT, value_sha256 TEXT NOT NULL,
 source_id TEXT NOT NULL, valid_from TEXT NOT NULL, valid_to TEXT,
 trust_rank INTEGER NOT NULL CHECK(trust_rank BETWEEN 0 AND 100),
 deleted INTEGER NOT NULL DEFAULT 0 CHECK(deleted IN (0,1)), supersedes TEXT,
 PRIMARY KEY(owner_id, project_id, fact_id),
 FOREIGN KEY(owner_id,project_id,source_id) REFERENCES sources(owner_id,project_id,source_id),
 FOREIGN KEY(owner_id,project_id,supersedes) REFERENCES facts(owner_id,project_id,fact_id)
);
CREATE INDEX fact_scope_key ON facts(owner_id,project_id,key_sha256);
CREATE INDEX fact_source ON facts(owner_id,project_id,source_id);
CREATE TABLE events (
 owner_id TEXT NOT NULL, project_id TEXT NOT NULL, revision INTEGER NOT NULL,
 operation TEXT NOT NULL, at TEXT NOT NULL, metadata_json TEXT NOT NULL,
 PRIMARY KEY(owner_id,project_id,revision)
);
"""


class MemoryLedger:
    """Open an existing ledger only; use create(path) to initialize a new file.

    No global singleton, implicit default database, model calls or background IO.
    All public reads re-open the file and refetch a consistent SQLite snapshot.
    """

    def __init__(self, path: str | Path):
        self.path = Path(path).expanduser().resolve()
        if not self.path.is_file():
            raise LedgerError("ledger_not_found")
        with self._connection() as conn:
            self._check_schema(conn)

    @classmethod
    def create(cls, path: str | Path) -> "MemoryLedger":
        target = Path(path).expanduser().resolve()
        if not target.parent.is_dir():
            raise LedgerError("parent_directory_not_found")
        try:
            with target.open("xb"):
                pass
        except FileExistsError:
            raise LedgerError("ledger_already_exists") from None
        conn = sqlite3.connect(target)
        try:
            conn.execute("PRAGMA journal_mode=DELETE")
            conn.execute("PRAGMA secure_delete=ON")
            conn.execute("PRAGMA foreign_keys=ON")
            conn.executescript(_DDL)
            conn.commit()
        finally:
            conn.close()
        return cls(target)

    @contextmanager
    def _connection(self, write: bool = False):
        conn = None
        try:
            conn = sqlite3.connect(self.path.as_uri() + "?mode=rw", uri=True, timeout=10)
            conn.row_factory = sqlite3.Row
            conn.execute("PRAGMA foreign_keys=ON")
            conn.execute("PRAGMA secure_delete=ON")
            if conn.execute("PRAGMA journal_mode").fetchone()[0].lower() != "delete":
                raise LedgerIntegrityError("unsupported_journal_mode")
            conn.execute("BEGIN IMMEDIATE" if write else "BEGIN")
            self._check_schema(conn)
            yield conn
            conn.commit()
        except sqlite3.DatabaseError:
            if conn is not None:
                conn.rollback()
            raise LedgerIntegrityError("ledger_database_unavailable") from None
        except BaseException:
            if conn is not None:
                conn.rollback()
            raise
        finally:
            if conn is not None:
                conn.close()

    @staticmethod
    def _check_schema(conn):
        try:
            rows = conn.execute("SELECT schema FROM metadata").fetchall()
        except sqlite3.DatabaseError:
            raise LedgerIntegrityError("invalid_ledger_schema") from None
        if len(rows) != 1 or rows[0][0] != SCHEMA:
            raise LedgerIntegrityError("invalid_ledger_schema")

    @staticmethod
    def _scope(owner_id: str, project_id: str) -> tuple[str, str]:
        return _identifier(owner_id), _identifier(project_id)

    @staticmethod
    def _revision(conn, scope) -> int:
        row = conn.execute("SELECT revision FROM scopes WHERE owner_id=? AND project_id=?", scope).fetchone()
        return row[0] if row else 0

    def revision(self, owner_id: str, project_id: str) -> int:
        scope = self._scope(owner_id, project_id)
        with self._connection() as conn:
            return self._revision(conn, scope)

    def _event(self, conn, scope, operation, metadata):
        # Never block a first privacy deletion behind a general append quota.
        # Deletion events are bounded by sources; repeated deletion is a no-op.
        if operation != "delete" and conn.execute("SELECT COUNT(*) FROM events").fetchone()[0] >= MAX_EVENTS:
            raise LedgerError("event_limit_reached")
        revision = self._revision(conn, scope) + 1
        conn.execute("INSERT INTO scopes VALUES (?,?,?) ON CONFLICT(owner_id,project_id) DO UPDATE SET revision=excluded.revision", (*scope, revision))
        conn.execute("INSERT INTO events VALUES (?,?,?,?,?,?)", (*scope, revision, operation, _stamp(), _json(metadata)))
        return revision

    def put_source(self, source: SourceRecord) -> int:
        with self._connection(write=True) as conn:
            return self._put_source(conn, source)

    def _put_source(self, conn, source):
        if not isinstance(source, SourceRecord):
            raise LedgerError("source_record_required")
        scope = (source.owner_id, source.project_id)
        if conn.execute("SELECT COUNT(*) FROM sources").fetchone()[0] >= MAX_SOURCES:
            raise LedgerError("source_limit_reached")
        forbidden = conn.execute("SELECT 1 FROM sources WHERE owner_id=? AND project_id=? AND (source_id=? OR (deleted=1 AND (sha256=? OR uri_sha256=?)))", (*scope, source.source_id, source.sha256, _hash(source.uri))).fetchone()
        if forbidden:
            raise LedgerError("source_exists_or_was_deleted")
        conn.execute("INSERT INTO sources VALUES (?,?,?,?,?,?,?,0)", (*scope, source.source_id, source.uri, source.text, source.sha256, _hash(source.uri)))
        return self._event(conn, scope, "put_source", {"source_id": source.source_id, "sha256": source.sha256, "uri_sha256": _hash(source.uri)})

    def put_fact(self, fact: FactRecord) -> int:
        with self._connection(write=True) as conn:
            return self._put_fact(conn, fact)

    def _put_fact(self, conn, fact):
        if not isinstance(fact, FactRecord):
            raise LedgerError("fact_record_required")
        if fact.deleted:
            raise LedgerError("use_explicit_delete")
        # Revalidate mutable JSON containers at the persistence boundary.
        value_json = _json(fact.value)
        scope = (fact.owner_id, fact.project_id)
        if conn.execute("SELECT COUNT(*) FROM facts").fetchone()[0] >= MAX_FACTS:
            raise LedgerError("fact_limit_reached")
        if conn.execute("SELECT 1 FROM facts WHERE owner_id=? AND project_id=? AND fact_id=?", (*scope, fact.fact_id)).fetchone():
            raise LedgerError("fact_id_already_exists")
        source = conn.execute("SELECT deleted FROM sources WHERE owner_id=? AND project_id=? AND source_id=?", (*scope, fact.source_id)).fetchone()
        if source is None or source[0]:
            raise LedgerError("active_source_required")
        if fact.supersedes is not None:
            old = conn.execute("SELECT key,valid_from,deleted FROM facts WHERE owner_id=? AND project_id=? AND fact_id=?", (*scope, fact.supersedes)).fetchone()
            if old is None or old["deleted"] or old["key"] != fact.key or fact.valid_from < old["valid_from"]:
                raise LedgerError("invalid_supersession")
        conn.execute("INSERT INTO facts VALUES (?,?,?,?,?,?,?,?,?,?,?,0,?)", (*scope, fact.fact_id, fact.key, _hash(fact.key), value_json, _hash(value_json), fact.source_id, fact.valid_from, fact.valid_to, fact.trust_rank, fact.supersedes))
        return self._event(conn, scope, "put_fact", {"fact_id": fact.fact_id, "source_id": fact.source_id, "key_sha256": _hash(fact.key), "value_sha256": _hash(value_json), "supersedes": fact.supersedes})

    def put_entry(self, source: SourceRecord, fact: FactRecord) -> int:
        """Commit raw evidence and its fact together, or retain neither."""
        if not isinstance(source, SourceRecord) or not isinstance(fact, FactRecord):
            raise LedgerError("source_and_fact_records_required")
        if (source.owner_id, source.project_id, source.source_id) != (fact.owner_id, fact.project_id, fact.source_id):
            raise LedgerError("source_fact_scope_mismatch")
        with self._connection(write=True) as conn:
            self._put_source(conn, source)
            return self._put_fact(conn, fact)

    @staticmethod
    def _load(conn, scope):
        sources = {r["source_id"]: dict(r) for r in conn.execute("SELECT * FROM sources WHERE owner_id=? AND project_id=?", scope)}
        facts = {r["fact_id"]: dict(r) for r in conn.execute("SELECT * FROM facts WHERE owner_id=? AND project_id=?", scope)}
        for source in sources.values():
            if source["deleted"]:
                if source["uri"] is not None or source["text"] is not None:
                    raise LedgerIntegrityError("unscrubbed_source_tombstone")
            elif source["text"] is None or source["uri"] is None or _hash(source["text"]) != source["sha256"] or _hash(source["uri"]) != source["uri_sha256"]:
                raise LedgerIntegrityError("source_integrity_failed")
        for fact in facts.values():
            source = sources.get(fact["source_id"])
            if source is None or (not fact["deleted"] and source["deleted"]):
                raise LedgerIntegrityError("source_link_integrity_failed")
            if fact["deleted"]:
                if fact["key"] is not None or fact["value_json"] is not None:
                    raise LedgerIntegrityError("unscrubbed_fact_tombstone")
            elif fact["key"] is None or fact["value_json"] is None or _hash(fact["key"]) != fact["key_sha256"] or _hash(fact["value_json"]) != fact["value_sha256"]:
                raise LedgerIntegrityError("fact_integrity_failed")
            if fact["supersedes"] is not None and fact["supersedes"] not in facts:
                raise LedgerIntegrityError("supersession_integrity_failed")
        return sources, facts

    @staticmethod
    def _current(facts, stamp):
        superseded = {r["supersedes"] for r in facts.values() if r["supersedes"] is not None and r["valid_from"] <= stamp}
        groups = {}
        for fact in facts.values():
            if fact["deleted"] or fact["fact_id"] in superseded or fact["valid_from"] > stamp or (fact["valid_to"] is not None and fact["valid_to"] <= stamp):
                continue
            groups.setdefault(fact["key"], []).append(fact)
        resolutions = {}
        for key, candidates in groups.items():
            rank = max(f["trust_rank"] for f in candidates)
            winners = sorted((f for f in candidates if f["trust_rank"] == rank), key=lambda f: f["fact_id"])
            status = "resolved" if len({f["value_json"] for f in winners}) == 1 else "conflict"
            resolutions[key] = (status, winners)
        return resolutions

    @staticmethod
    def _fact_view(fact, source):
        return {"fact_id": fact["fact_id"], "owner_id": fact["owner_id"], "project_id": fact["project_id"], "key": fact["key"], "value": json.loads(fact["value_json"]), "source_id": fact["source_id"], "source_sha256": source["sha256"], "valid_from": fact["valid_from"], "valid_to": fact["valid_to"], "trust_rank": fact["trust_rank"], "deleted": False, "supersedes": fact["supersedes"]}

    @staticmethod
    def _eligible_source_ids(sources, facts, current):
        # A raw source is safe only when EVERY linked fact is a current resolved
        # top-trust version. This intentionally also excludes lower-rank evidence.
        resolved_ids = {f["fact_id"] for status, group in current.values() if status == "resolved" for f in group}
        linked = {}
        for fact in facts.values():
            linked.setdefault(fact["source_id"], set()).add(fact["fact_id"])
        return {sid for sid, ids in linked.items() if ids and ids <= resolved_ids and not sources[sid]["deleted"]}

    def _snapshot(self, conn, scope, stamp, sources, facts, current):
        resolved, conflicts = [], []
        for key in sorted(current):
            status, group = current[key]
            views = [self._fact_view(f, sources[f["source_id"]]) for f in group]
            if status == "resolved":
                # Identical values are corroboration, with stable representative.
                resolved.append({**views[0], "corroborating_fact_ids": [v["fact_id"] for v in views]})
            else:
                conflicts.append({"key": key, "facts": views})
        return {"schema": SCHEMA, "owner_id": scope[0], "project_id": scope[1], "as_of": stamp, "version": self._revision(conn, scope), "facts": resolved, "conflicts": conflicts}

    def snapshot(self, owner_id: str, project_id: str, as_of=None) -> dict:
        scope, stamp = self._scope(owner_id, project_id), _stamp(as_of)
        with self._connection() as conn:
            sources, facts = self._load(conn, scope)
            return self._snapshot(conn, scope, stamp, sources, facts, self._current(facts, stamp))

    def resolve(self, owner_id: str, project_id: str, key: str, as_of=None) -> dict:
        _text(key, 500, "invalid_fact_key")
        snapshot = self.snapshot(owner_id, project_id, as_of)
        for conflict in snapshot["conflicts"]:
            if conflict["key"] == key:
                return {"status": "conflict", "key": key, "as_of": snapshot["as_of"], "version": snapshot["version"], "fact": None, "facts": conflict["facts"]}
        for fact in snapshot["facts"]:
            if fact["key"] == key:
                return {"status": "resolved", "key": key, "as_of": snapshot["as_of"], "version": snapshot["version"], "fact": fact, "facts": [fact]}
        return {"status": "missing", "key": key, "as_of": snapshot["as_of"], "version": snapshot["version"], "fact": None, "facts": []}

    def eligible_sources(self, owner_id: str, project_id: str, as_of=None) -> tuple[SourceRecord, ...]:
        scope, stamp = self._scope(owner_id, project_id), _stamp(as_of)
        with self._connection() as conn:
            sources, facts = self._load(conn, scope)
            eligible = self._eligible_source_ids(sources, facts, self._current(facts, stamp))
            return tuple(SourceRecord(sid, *scope, sources[sid]["uri"], sources[sid]["text"], sources[sid]["sha256"]) for sid in sorted(eligible))

    @staticmethod
    def _tokens(query: str) -> set[str]:
        _text(query, 2_000, "invalid_query")
        return set(re.findall(r"\w+", query.casefold()))

    def retrieve(self, query: str, owner_id: str, project_id: str, as_of=None) -> list[dict]:
        tokens = self._tokens(query)
        snapshot = self.snapshot(owner_id, project_id, as_of)
        scored = []
        for fact in snapshot["facts"]:
            score = len(tokens & set(re.findall(r"\w+", (fact["key"] + " " + _json(fact["value"])).casefold())))
            if score:
                scored.append((score, fact))
        return [fact for _, fact in sorted(scored, key=lambda pair: (-pair[0], pair[1]["key"], pair[1]["fact_id"]))]

    def raw_fallback(self, query: str, owner_id: str, project_id: str, as_of=None) -> tuple[SourceRecord, ...]:
        # Only registered current fact evidence can be fallback. Unlinked episodes
        # are never silently admitted, and a conflict never escapes via raw text.
        tokens = self._tokens(query)
        scope, stamp = self._scope(owner_id, project_id), _stamp(as_of)
        with self._connection() as conn:
            sources, facts = self._load(conn, scope)
            current = self._current(facts, stamp)
            if any(status == "conflict" for status, _ in current.values()):
                return ()
            # The same lexical criterion used by retrieve() must abstain from
            # raw fallback when structured evidence already covers the query.
            if any(tokens & set(re.findall(r"\w+", (fact["key"] + " " + fact["value_json"]).casefold()))
                   for _, group in current.values() for fact in group):
                return ()
            eligible = self._eligible_source_ids(sources, facts, current)
            return tuple(SourceRecord(sid, *scope, sources[sid]["uri"], sources[sid]["text"], sources[sid]["sha256"]) for sid in sorted(eligible) if tokens & set(re.findall(r"\w+", sources[sid]["text"].casefold())))

    def export(self, owner_id: str, project_id: str, as_of=None) -> dict:
        # A single transaction binds export data and version, avoiding mixed writes.
        scope, stamp = self._scope(owner_id, project_id), _stamp(as_of)
        with self._connection() as conn:
            sources, facts = self._load(conn, scope)
            current = self._current(facts, stamp)
            result = self._snapshot(conn, scope, stamp, sources, facts, current)
            eligible = self._eligible_source_ids(sources, facts, current)
            result["sources"] = [SourceRecord(sid, *scope, sources[sid]["uri"], sources[sid]["text"], sources[sid]["sha256"]).to_dict() for sid in sorted(eligible)]
            result["source_valid_from"] = {sid: min(f["valid_from"] for status, group in current.values()
                if status == "resolved" for f in group if f["source_id"] == sid) for sid in sorted(eligible)}
            return result

    def _delete(self, owner_id, project_id, reason, fact_id=None, source_id=None):
        scope = self._scope(owner_id, project_id)
        _text(reason, 2_000, "deletion_reason_required")
        target_id = _identifier(fact_id if fact_id is not None else source_id)
        with self._connection(write=True) as conn:
            sources, facts = self._load(conn, scope)
            if fact_id is not None and target_id not in facts or source_id is not None and target_id not in sources:
                raise LedgerError("delete_target_not_found")
            keys = {facts[target_id]["key_sha256"]} if fact_id is not None else set()
            source_ids = {target_id} if source_id is not None else set()
            affected = set()
            while True:
                expanded = {fid for fid, fact in facts.items() if fact["key_sha256"] in keys or fact["source_id"] in source_ids}
                if expanded == affected:
                    break
                affected = expanded
                keys.update(facts[fid]["key_sha256"] for fid in affected)
                source_ids.update(facts[fid]["source_id"] for fid in affected)
            changed = any(not facts[fid]["deleted"] for fid in affected) or any(not sources[sid]["deleted"] for sid in source_ids)
            if changed:
                for fid in sorted(affected):
                    conn.execute("UPDATE facts SET key=NULL,value_json=NULL,deleted=1 WHERE owner_id=? AND project_id=? AND fact_id=?", (*scope, fid))
                for sid in sorted(source_ids):
                    conn.execute("UPDATE sources SET uri=NULL,text=NULL,deleted=1 WHERE owner_id=? AND project_id=? AND source_id=?", (*scope, sid))
            receipt = {"deletion_id": str(uuid4()), "fact_ids": sorted(affected), "source_ids": sorted(source_ids), "key_sha256": sorted(keys), "reason_sha256": _hash(reason)}
            audit_receipt = {"deletion_id": receipt["deletion_id"], "fact_ids_sha256": _hash(json.dumps(receipt["fact_ids"])), "source_ids_sha256": _hash(json.dumps(receipt["source_ids"])), "key_hashes_sha256": _hash(json.dumps(receipt["key_sha256"])), "reason_sha256": receipt["reason_sha256"], "fact_count": len(affected), "source_count": len(source_ids)}
            revision = self._event(conn, scope, "delete", audit_receipt) if changed else self._revision(conn, scope)
            return {**receipt, "owner_id": owner_id, "project_id": project_id, "version": revision, "fact_count": len(affected), "source_count": len(source_ids), "scope": "all_key_versions_and_transitive_shared_sources", "physical_erasure_guaranteed": False}

    def delete_fact(self, fact_id: str, owner_id: str, project_id: str, reason: str) -> dict:
        return self._delete(owner_id, project_id, reason, fact_id=fact_id)

    def delete_source(self, source_id: str, owner_id: str, project_id: str, reason: str) -> dict:
        return self._delete(owner_id, project_id, reason, source_id=source_id)

    def audit(self, owner_id: str, project_id: str) -> list[dict]:
        scope = self._scope(owner_id, project_id)
        with self._connection() as conn:
            self._load(conn, scope)
            return [{"version": r["revision"], "operation": r["operation"], "at": r["at"], "metadata": json.loads(r["metadata_json"])} for r in conn.execute("SELECT * FROM events WHERE owner_id=? AND project_id=? ORDER BY revision", scope)]

    def verify(self, owner_id: str, project_id: str) -> dict:
        scope = self._scope(owner_id, project_id)
        with self._connection() as conn:
            sources, facts = self._load(conn, scope)
            if conn.execute("PRAGMA foreign_key_check").fetchone() is not None:
                raise LedgerIntegrityError("foreign_key_integrity_failed")
            return {"valid": True, "schema": SCHEMA, "version": self._revision(conn, scope), "source_count": len(sources), "fact_count": len(facts), "deleted_source_count": sum(s["deleted"] for s in sources.values()), "deleted_fact_count": sum(f["deleted"] for f in facts.values())}
