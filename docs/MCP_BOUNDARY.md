# MCP: verificare locală înainte de integrare

Inspecția checkout-ului din 20 noiembrie 2026 nu a găsit dependențe ori configurații
active pentru serverele MCP de referință Git, Filesystem sau Everything. Singura
mențiune anterioară este un draft istoric stdio, cu sursa nerecuperată, în
`docs/topics/INTEGRATIONS.md`. Acest modul nu instalează și nu actualizează servere.

Sursa primară verificată este [release-ul oficial v2.5.0 din 18 noiembrie](https://github.com/modelcontextprotocol/servers/releases/tag/v2.5.0):
Git `2026.11.18`, Filesystem `2.4.0`, Everything `2.3.1` și limite opt-in pentru
Memory `2.2.1`. Versiunile npm istorice de forma `2026.x.y` se ordonează peste `2.x`
fără să reprezinte remedierea; verificarea noastră le refuză pentru serverele npm.
Acestea sunt praguri pentru verificare, nu o garanție că nu există alte probleme.

## API și politică

`integrations.mcp_boundary` oferă exclusiv operații locale de preflight:

- `CapabilityManifest`: server, versiune, rădăcini absolute explicite, capabilități
  dintr-o listă finită, etichetă de identitate și `network=False` obligatoriu.
- `admit_repository`: inventariază metadate și citește limitat numai configurația
  și indexul Git pentru verificare. Nu invocă Git. Refuză legături simbolice,
  puncte reparse, hardlink-uri, `.git` indirect, submodule, worktree-uri, alternates,
  hook-uri, configurații active și extensii de index. Acceptă doar configurație
  `core` inertă, SHA1 index v2 cu fișiere obișnuite și un număr finit de intrări.
  Snapshot-ul conține un digest pentru inspecție; nu este o copie izolată ori o
  aprobare pentru folosirea ulterioară a acelorași căi.
- `build_launch_spec`: pregătește o propunere inspectabilă cu executabil absolut,
  hash SHA256 fixat, cwd explicit, argumente limitate și mediu construit explicit.
  Nu moștenește `PATH`, `HOME`, proxy-uri, `PYTHONPATH`, `GIT_DIR`, `GIT_WORK_TREE`,
  `GIT_INDEX_FILE`, configurații Git injectate sau cheile lor numerotate. Dezactivează
  configurația globală/system, lazy fetch și prompturile interactive.
- `validate_graph` / `admit_graph_update`: limitează numărul nodurilor, muchiilor
  și dimensiunea reprezentării JSON; refuză referințe incomplete, duplicate și
  valori nefinite. O actualizare respinsă nu modifică graful primit.

Politica este intenționat strictă: un checkout obișnuit cu un remote configurat,
hook-uri `.sample` sau extensii de index poate fi refuzat. Pregătirea unei copii
curate trebuie realizată separat, cu autorizare și fără executarea conținutului
repo-ului. Această versiune nu produce automat o copie și nu deschide un server.

## Limita care rămâne obligatorie

`LaunchSpec.execution_allowed` este întotdeauna `False`, iar
`require_real_execution` refuză întotdeauna. Nu există funcție care lansează
procese, pornește MCP ori deschide conexiuni. O etichetă de cont și un boolean
furnizat de apelant nu demonstrează identitatea efectivă sau izolarea.

Execuția reală necesită o implementare externă și verificată pentru identitate OS
separată, acces limitat la sistemul de fișiere și blocarea rețelei la nivel OS.
Nu există încă adaptor pentru această atestare. `network=False` declară o cerință;
nu configurează firewall-ul. Nu numim această etapă sandbox.

Verificările `lstat`, identitatea handle-ului și verificările repetate reduc
schimbările detectabile între verificare și citire. Nu închid toate cursele
TOCTOU, mai ales pe Windows. Release-ul oficial documentează că listarea
Filesystem pe Windows nu este încă ancorată la handle-ul directorului validat.
Deschiderea unui handle urmată de refuz nu înseamnă zero acces fizic. Execuția
ulterioară pe o cale validată anterior rămâne nesuportată și este refuzată.

Testele folosesc exclusiv fișiere sintetice. Acoperă configurații ostile, index
cu traversare, gitdir indirect, alternates, hook-uri, submodule și, unde OS permite,
symlink spre un sentinel exterior plus înlocuirea configurației înainte de open.
Interzic procesele/rețeaua și verifică absența citirii sentinelului în aceste cazuri
controlate. Aceste teste nu dovedesc izolarea unui server real.
