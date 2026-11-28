# Registru local de fapte

Mod opțional, introdus pentru brief-ul din 20 noiembrie 2026. Implementarea și
verificarea acestei etape sunt din 28 noiembrie. Nu migrează automat baza veche.

## Folosire în interfață

1. Conectează sau creează un proiect în sidebar.
2. Deschide **Registru de fapte separat** și alege un fișier nou într-un folder
   existent, de exemplu `data/facts.db`. Apasă **Creează și conectează registrul**.
3. Completează cheia, valoarea, URI-ul și textul dovezii, prioritatea sursei și,
   opțional, data de expirare ISO 8601 cu fus orar. Apasă **Salvează faptul cu dovadă**.
4. Pentru o versiune nouă a aceleiași chei, alege faptul din **Înlocuiește faptul**.
   Două valori independente la aceeași prioritate produc conflict; conversația
   se oprește înainte de model până la rezolvare explicită.
5. Pentru ștergere, selectează faptul și confirmă cascada descrisă în formular.

Un registru existent poate fi conectat din formularul proiectului, bifând
**Folosește registrul separat de fapte**. Registrul și Synapse sunt incompatibile
în aceeași sesiune. Acesta este un mod separat de memoria clasică.

În modul registru, contextul modelului conține numai identitatea proiectului,
capul jurnalului și faptele curente. Memoria clasică, titlul, obiectivele,
sarcinile și istoricul chatului nu sunt trimise modelului. Fiecare mesaj recitește
registrul. După inferență se verifică din nou revizia și faptele curente, inclusiv
expirarea fără modificarea fișierului; un răspuns depășit este respins.

## Contractul datelor

`SourceRecord(source_id, owner_id, project_id, uri, text, sha256)` și
`FactRecord(fact_id, owner_id, project_id, key, value, source_id, valid_from,
valid_to=None, trust_rank=0, deleted=False, supersedes=None)` sunt înregistrări
versionate explicit. Folosește ID-uri opace; nu pune date private în identificatori.
Valorile sunt JSON finit, cu dimensiune limitată. Intervalele sunt `[from, to)`.
Prioritatea mai mare câștigă; valori diferite cu prioritate maximă egală produc
conflict. Coroborarea păstrează toate ID-urile concordante. O versiune înlocuită
nu reapare după expirarea succesorului.

`MemoryLedger.create(path)` creează exclusiv un fișier nou. Constructorul deschide
doar unul existent. `put_entry(source, fact)` salvează ambele într-o tranzacție:
eșecul faptului nu lasă sursa brută orfană. `put_source`/`put_fact` există separat
pentru fluxuri explicite. `snapshot`, `resolve`, `retrieve`, `export`, `revision`
și `verify` recitesc SQLite; nu există singleton ori index persistent.

`raw_fallback` refuză căutarea brută dacă potrivirea lexicală din registru răspunde
deja sau există un conflict. Primește numai surse legate exclusiv de versiuni
curente, rezolvate, cu prioritate maximă. Sursele fără fapte, expirate ori legate
și de o versiune veche sunt excluse conservator. Nu este căutare semantică.

Limite: 1.000 surse, 3.000 versiuni și 10.000 evenimente de scriere obișnuite.
Prima ștergere rămâne posibilă după atingerea cotei de evenimente; ștergerile
repetate sunt fără efect și nu cresc jurnalul.

## Ce șterge și ce nu poate demonstra

`delete_fact` închide tranzitiv relația dintre aceeași cheie logică și sursele
comune: elimină toate versiunile, textele/URI-urile surselor și orice fapt legat
de acele surse. `delete_source` aplică aceeași închidere. Rezultatul poate șterge
mai multe chei decât cea selectată. Rămân doar ID-uri opace, momente și hash-uri;
inclusiv motivul este păstrat numai ca hash. Reintroducerea aceluiași ID, URI sau
conținut de sursă șters în aceeași sferă este refuzată.

SQLite folosește `secure_delete=ON` și jurnal DELETE; WAL este refuzat.
Aceasta este ștergere relațională în registrul activ. Nu dovedește erasure fizic
pe SSD, în RAM, snapshot-uri OS ori backupuri și nu identifică automat copii
semantice din surse fără legătură. Hash-urile nu sunt criptare. Registrul nu este
un boundary de autentificare între utilizatorii aceluiași proces și nu rezistă
unui atacator care poate rescrie fișierul și metadatele sale.

Nu șterge jurnalul clasic append-only, Synapse, fișierele utilizatorului sau
backupurile. Datele deja trimise unui model înaintea cererii de ștergere nu pot
fi retrase; verificarea finală suprimă rezultatul dacă starea s-a schimbat.
Textul introdus ulterior manual și halucinațiile modelului nu pot fi garantate
prin această regulă. Probele cu executor simulat verifică doar datele admise.

## Control simplu de retrieval

`eaon_memory.bridge.BridgeBaseline(ledger).query(query, owner, project)` folosește
BM25 plus cosine pe frecvențe de tokenuri, fără embedding ori model suplimentar.
Selectează cel mult 20 surse, în buget, le redă cronologic și înlănțuie notele cu
hash-uri. Exportul este atomic, fără index persistent; o schimbare/expirare în
timpul query-ului îl invalidează. Corpusul admis este limitat la un milion de
caractere. Este un control inspirat de BRIDGE, nu reproducerea algoritmului ori
a rezultatelor lucrării. Registrul structurat rămâne sursa chatului; baseline-ul
este separat pentru comparații.

CLI după crearea explicită a celor două baze:

```powershell
.\.venv\Scripts\python.exe main.py --project-db data/proiect.db --project-id p --ledger-db data/facts.db -p "Ce știm acum?"
```

`python scripts/replay_memory_ledger.py` rulează experimentul sintetic separat.
Consultați [replay](FULL_STACK_REPLAY.md), [brief](briefs/2026-11-20.md) și
testele `tests/memory`, `tests/test_ledger_context.py`, `tests/ledger_ui_probe.py`.
