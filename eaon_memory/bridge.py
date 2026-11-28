"""Small local retrieval control inspired by BRIDGE, not a paper reproduction.

BM25 plus token-count cosine (no downloaded embedding model), bounded results
rendered chronologically. Sources are refetched on EVERY query from the ledger;
there is no persistent index or retained source text that can survive deletion.
"""
from collections import Counter
from hashlib import sha256
import json
import math
import re

from .ledger import LedgerError, SourceRecord


def _tokens(text):
    return re.findall(r"\w+", text.casefold(), flags=re.UNICODE)


class BridgeBaseline:
    def __init__(self, ledger):
        self.ledger = ledger

    def query(self, query, owner_id, project_id, *, limit=5, budget_chars=8000, as_of=None):
        if type(query) is not str or not 0 < len(query.strip()) <= 4000:
            raise LedgerError("invalid_query")
        if type(limit) is not int or not 1 <= limit <= 20:
            raise LedgerError("invalid_limit")
        if type(budget_chars) is not int or not 1000 <= budget_chars <= 16000:
            raise LedgerError("invalid_budget")
        snapshot = self.ledger.export(owner_id, project_id, as_of)
        sources = [SourceRecord(**source) for source in snapshot["sources"]]
        if sum(len(source.text) for source in sources) > 1_000_000:
            raise LedgerError("baseline_input_too_large")
        # Non-atomic reads are admissible only if no intervening mutation occurred.
        version = snapshot["version"]
        if self.ledger.revision(owner_id, project_id) != version:
            raise LedgerError("ledger_changed")
        query_counts = Counter(_tokens(query))
        vectors = [Counter(_tokens(source.text)) for source in sources]
        average_length = sum(sum(v.values()) for v in vectors) / max(len(vectors), 1)
        df = Counter(token for vector in vectors for token in vector)
        ranked = []
        qnorm = math.sqrt(sum(v * v for v in query_counts.values()))
        for source, vector in zip(sources, vectors):
            length = sum(vector.values())
            bm25 = sum(math.log(1 + (len(vectors) - df[token] + .5) / (df[token] + .5)) *
                vector[token] * 2.2 / (vector[token] + 1.2 * (.25 + .75 * length / max(average_length, 1)))
                for token in query_counts if vector[token])
            norm = math.sqrt(sum(v * v for v in vector.values()))
            cosine = sum(count * vector[token] for token, count in query_counts.items()) / (qnorm * norm) if qnorm and norm else 0
            score = bm25 / (1 + bm25) + cosine
            if score:
                ranked.append((score, source))
        ranked.sort(key=lambda item: (-item[0], item[1].source_id))
        dates = snapshot["source_valid_from"]
        chosen = []
        for score, source in ranked[:limit]:
            candidate = {"source_id": source.source_id, "uri": source.uri, "text": source.text,
                         "sha256": source.sha256, "observed_at": dates[source.source_id],
                         "score": round(score, 8)}
            if len(json.dumps(chosen + [candidate], ensure_ascii=False)) <= budget_chars - 600:
                chosen.append(candidate)
        chosen.sort(key=lambda item: (item["observed_at"], item["source_id"]))
        previous = None
        for note in chosen:
            note["previous_note_sha256"] = previous
            previous = sha256(json.dumps(note, sort_keys=True, ensure_ascii=False).encode()).hexdigest()
            note["note_sha256"] = previous
        result = {"schema": "eaon.bridge-control.v1", "method": "bm25+token_count_cosine",
                  "authority": "retrieval_only_no_actions", "ledger_revision": version, "notes": chosen}
        if len(json.dumps(result, ensure_ascii=False)) > budget_chars:
            raise LedgerError("budget_exceeded")
        current = self.ledger.snapshot(owner_id, project_id, as_of)
        if (current["version"] != version or current["facts"] != snapshot["facts"] or
                current["conflicts"] != snapshot["conflicts"]):
            raise LedgerError("ledger_changed")
        return result
