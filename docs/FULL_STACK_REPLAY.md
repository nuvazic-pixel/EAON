# Replay complet, local și sintetic

`core/full_stack_replay.py` verifică lanțul prompt → raw output → parser →
validator → executor → result. Executorul este fix și inert: construiește un
dicționar în memorie. Nu există înregistrare de tooluri, shell, rețea sau apel de
model. Rezultatele acestui harness nu estimează calitatea unui LLM și nu dovedesc
fiabilitatea unui executor real.

## Contractul executabil

`FullStackReplay(ledger, owner_id, project_id)` citește o singură cheie explicită.
Promptul efemer conține doar faptul curent rezolvat. Lipsa sau conflictul produce
abținere în adaptorul sintetic. Parserul admite exact:

```json
{"intent":"remembered_value","arguments":{"key":"example","value":"current"},"evidence_ids":["opaque-fact-id"]}
```

Cheile JSON duplicate sau necunoscute, alte intenții, numerele nefinite,
structurile prea adânci și depășirea limitelor sunt respinse. Limitele sunt
20.000 bytes pentru raw output, 128 noduri, adâncime 6 și 4.000 caractere pe
valoare text. Acestea sunt limite ale contractului, nu recomandări pentru model.

Validatorul verifică cheia cerută, identificatorul dovezii, valoarea JSON exactă,
revizia și rezoluția curentă. Verifică din nou înainte de executor și după el.
Rezoluția include valabilitatea temporală: expirarea sau activarea unui fapt
poate invalida rezultatul chiar dacă revizia bazei nu s-a schimbat. Dacă starea
se schimbă după execuția inertă, chitanța spune `BLOCKED`, `executed=true` și nu
eliberează rezultatul. `executed` descrie ce s-a întâmplat, nu succesul admiterii.

Verificările repetate nu constituie o tranzacție atomică împreună cu un serviciu
extern. Un executor real ar necesita un protocol separat de autorizare și
commit, cu verificarea autorității chiar la efectul extern. Acest modul nu îl
implementează și nu îl simulează printr-un flag.

## Traseu și proveniență

Fiecare chitanță are șase spanuri legate prin `trace_id`, `span_id`,
`parent_span`, digesturi de intrare/ieșire, `schema_version`, `parser_version`
și `result_origin=synthetic_mock`. Etapele rămase după refuz sunt marcate
`blocked`; cele omise pentru abținere sunt `abstain`.

`contract_sha256` leagă versiunile promptului, parserului, validatorului și
executorului, limitele și schema admisă, digesturile fișierelor sursă replay și
ledger și un digest al mediului Python/OS. Un fișier modificat produce alt
contract; chitanța nu reprezintă o atestare externă a integrității calculatorului.

Chitanțele păstrează metadate și digesturi. Nu conțin cheia, valoarea, sursa,
promptul, raw output sau argumentele executorului. `prepare_prompt` și
`fixed_mock_output` expun șiruri efemere numai pentru testare locală; nu le
înregistrați în loguri. Digesturile nu sunt anonimizare criptografică pentru
valori cu entropie redusă și trebuie păstrate în același perimetru de date.

## Metrica și experimentul cu 30 de fapte

`ActionOracle` este rezultatul așteptat, definit de autorul fixture-ului.
`summarize_replays` calculează Memory-Enabled Action Accuracy ca proporția de
cazuri cu oracol în care intenția și argumentele corespund exact rezultatului
așteptat. Abținerea corectă este punctată; un refuz tehnic sau o valoare greșită
primește zero. Cazurile fără oracol sunt raportate separat și nu intră în
numitor. Aceasta nu este retrieval recall și nu este un scor de model.

Din rădăcina repository-ului, în mediul Python existent:

```powershell
.venv\Scripts\python.exe -X utf8 scripts\replay_memory_ledger.py
```

Scriptul creează un director temporar nou și o bază exclusiv sintetică. Nu
deschide baze de utilizator. Cele 30 de chei au 50 de versiuni în total: 10 sunt
înlocuite, 10 intră în conflict, iar toate 30 sunt apoi șterse. Cele trei faze
conțin 90 de replay-uri. Probele finale verifică absența tuturor valorilor
șterse în prompt, raw output, chitanțe, export și fallback; nu există argumente
de executor pentru faptele șterse. Outputul scriptului este numai un agregat
JSON. Un scor sintetic de 1,0 confirmă aceste fixture-uri deterministe; nu se
transferă unui model sau unor date reale.

Testele suplimentare introduc JSON ostil, valori fără dovadă, ID-uri vechi,
scope străin, ștergere la granița parserului/executorului și expirare fără
scriere în bază. Verificarea datelor stocate și ștergerea relațională sunt
responsabilitatea `eaon_memory/ledger.py`; acest replay nu șterge backupuri,
alte baze sau text reintrodus manual.
