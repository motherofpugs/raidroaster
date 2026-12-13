# RaidRoster

Raid-összeállító egy World of Warcraft-stílusú guildnek. A játékosok karakterekkel
jelentkeznek egy raidre. Az alkalmazás eldönti, ki fér be a szerepenkénti
létszámokba, ki ül a padon és miért, valamint hogy indítható-e a raid. A lezárt
raidek döntései mentődnek, és a későbbi raideknél előnyt adnak annak, aki sokat ült a
padon.

## Felhős elérés

- Felület: https://raidroaster.streamlit.app/
- Backend: https://raidroaster-api.onrender.com (API-dokumentáció: https://raidroaster-api.onrender.com/docs)

**Üzemeltetési korlátok:**

- A Render ingyenes backendje 15 perc tétlenség után leáll, ezért az első kérés
  kb. egy percig tarthat.
- Az ingyenes PostgreSQL-példány a létrehozása után 30 nappal lejár, ezért a
  karbantartó program időben új példányra cseréli. A jelenlegi példány 2027. január
  12-én jár le.
- Munkaterületenként egy ingyenes adatbázis lehet, ezért csere közben pár percig
  nincs adatbázis. A próbacserénél ez kb. 3 perc volt.

## 1. Az alkalmazás

### Fő funkciók

- Raid létrehozása szerepenkénti létszámmal (tank, healer, DPS) és minimum item
  levellel.
- Jelentkezés egy karakterrel. Játékosonként raidenként csak egy jelentkezés lehet.
- Az összeállítás élő előnézete: kiválasztottak, padon ülők az okkal együtt, hiányzó
  szerepek.
- A raid lezárása: a döntés mentődik, és később nem számolódik újra.
- Statisztika: ki hányszor ült a padon és miért, valamint karakterek szerepenként.

### A feldolgozási szabály: `build_roster` (`core/roster.py`)

**Bemenet:**

- `Requirements`: hány tank, healer és DPS kell, és mi a minimum item level.
- A jelentkezők (`Candidate`): szerep, item level, jelentkezési idő, és hogy hányszor
  ült a padon a raid előtti utolsó 3 lezárt raiden (`benched_count`).

**Lépések:**

1. `validate_requirements`: a létszám nem lehet negatív, legalább egy szerepre kell
   igény, és a minimum item level nem lehet negatív. Hibás igénynél `ValueError`.
2. `split_by_item_level`: aki a minimum alatt van, kiesik (`low_item_level`). Aki
   pontosan a minimumon van, bekerülhet.
3. Szerepenként rangsor a `rank_key` szerint: előbb az, aki többször ült a padon,
   utána a magasabb item level, a korábbi jelentkezés, végül a kisebb azonosító. Így a
   sorrend mindig egyértelmű.
4. Szerepenként a rangsor első N tagja bekerül, a többiek a padra kerülnek
   (`role_full`).

**Kimenet:** `RosterResult` a kiválasztottakkal, a padon ülőkkel és okukkal, valamint
a szerepenként hiányzó létszámmal. A raid akkor indítható (`can_start`), ha nincs
hiány.

**Korlátok:**

- Csak a helyhiány miatti padozás ad előnyt, az alacsony item level nem.
- Hiányos raid nem zárható le (409).
- A szabály nem foglalkozik a kasztokkal és a csapat összetételével, csak a
  szerepekkel.

### Adatforrás

Fiktív guild, amit a `python -m backend.seed` tölt be üres adatbázisba (`backend/seed.py`):
20 játékos, 25 karakter (20 fő és 5 másodlagos), 3 lezárt raid 2026 novemberéből és
egy nyitott raid 2027 januárjából. A nyitott raidről két healer hiányzik, ezért
betöltés után még nem indítható. Valódi személyes adat nincs benne.

### Komponensek és adatút

| Komponens | Fájlok | Feladat |
|---|---|---|
| Frontend | `frontend/app.py`, `frontend/api_client.py` | Streamlit-felület, csak az API-t hívja |
| Backend | `backend/main.py`, `backend/schemas.py` | FastAPI-végpontok, Pydantic-sémák, hibakódok |
| Feldolgozás | `backend/services.py`, `backend/repository.py`, `core/roster.py` | szolgáltatásosztályok, lekérdezések, a szabály |
| Adatbázis | `backend/models.py`, `backend/database.py` | SQLAlchemy ORM, PostgreSQL (felhő) vagy SQLite (helyben) |
| Karbantartás | `maintenance/` | időzített ellenőrzés és adatbáziscsere |

**Adatút egy jelentkezésnél:** Streamlit űrlap → `api_client.signup` →
`POST /raids/{id}/signups` → `RosterService.signup` → `Signup` rekord az adatbázisban.
Utána a felület a `GET /raids/{id}/roster` végponttal kéri le az új összeállítást, ezt
a `RosterService.preview` a `build_roster`-rel számolja ki.

## 2. Paradigmák

- **Funkcionális:** a `core/roster.py` függvényei (`build_roster`, `rank_key`,
  `split_by_item_level`, `validate_requirements`) és a `maintenance/decisions.py`
  `decide` függvénye tiszták: azonos bemenetre azonos eredményt adnak, nem módosítják
  a bemenetüket, és nem nyúlnak fájlhoz, adatbázishoz vagy hálózathoz. Az adatosztályok
  `frozen=True` beállításúak, az eredmény `tuple`. A `decide` a pontos időt is
  paraméterként kapja, ezért tesztelhető.
- **Objektumorientált:** a `RosterService` és a `CharacterService`
  (`backend/services.py`) fogja össze a jelentkezés, az előnézet és a lezárás
  szabályait a tranzakciókezeléssel együtt. A `RenderClient`
  (`maintenance/render_client.py`) a Render API-t kezeli újrapróbálkozással, a
  `BackendClient` a telepített backendet ellenőrzi, a `StateStore` pedig a futási
  állapotot menti.
- **Procedurális:** a `maintenance/swap.py` a cserét 11 egymás utáni lépésfüggvényre
  bontja (`STEPS`), ezeket az `execute_swap` futtatja sorban, és minden lépés után menti
  az állapotot.

## 3. Használat

### Telepítés

Támogatott környezet: Windows 11, PowerShell, Python 3.14 (`.python-version`). A
karbantartó programhoz Docker Desktop is kell, mert a `pg_dump` és a `pg_restore` a
`postgres:18-alpine` képből fut, így nem kell külön PostgreSQL-t telepíteni.

```powershell
python -m venv .venv
.venv\Scripts\Activate.ps1
python -m pip install -r requirements.txt
Copy-Item .env.example .env
```

A `.env` beállításai (a mintaértékek a `.env.example`-ben vannak):

| Név | Jelentés |
|---|---|
| `DATABASE_URL` | adatbázis-kapcsolat, helyben `sqlite:///./raidroster.db` |
| `API_URL` | a backend címe a frontendnek, helyben `http://127.0.0.1:8000` |
| `LOG_LEVEL` | naplózási szint |
| `MAINTENANCE_MODE` | `true` esetén a backend minden írást 503-mal elutasít |
| `RENDER_*`, `MAINTENANCE_AT`, `RENEW_BEFORE_DAYS`, `CHECK_INTERVAL_MINUTES` | a karbantartó program beállításai, lásd lent |

Az illesztőprogram a `psycopg` 3. A Render-féle `postgres://` címet a
`backend/config.py` alakítja át.

### Adatbázis-inicializálás

```powershell
python -m backend.seed
```

Létrehozza a táblákat, és ha az adatbázis üres, betölti a mintaadatot. A backend
induláskor is létrehozza a hiányzó táblákat, de mintaadatot nem tölt be.

### Indítás és leállítás

Mindhárom komponens egyszerre:

```powershell
python start.py                       # backend, frontend és egyszeri karbantartó ellenőrzés
python start.py --maintenance run     # időzített ellenőrzéssel
python start.py --maintenance off     # karbantartó nélkül
```

A felület a http://localhost:8501 címen érhető el. **Leállítás: Ctrl+C.** Ilyenkor a
`start.py` megvárja, hogy mindhárom folyamat szabályosan leálljon, és ami 15
másodperc alatt sem áll le, azt leállítja. Ha a backend vagy a frontend hibával
kilép, a többit is leállítja. A `start.py` sosem ad törlési engedélyt, ezért
adatbázist nem cserél.

Külön terminálban is indíthatók:

```powershell
uvicorn backend.main:app --reload
streamlit run frontend/app.py
```

### API-végpontok

| Metódus | Útvonal | Feladat | Fontosabb hibák |
|---|---|---|---|
| GET | `/characters` | karakterek listája | |
| POST | `/characters` | új karakter | 404 nincs játékos, 409 foglalt név |
| PATCH | `/characters/{id}` | item level módosítása | 404 |
| GET | `/raids` | raidek listája | |
| POST | `/raids` | új raid | 422 hibás igény |
| POST | `/raids/{id}/signups` | jelentkezés | 404, 409 már jelentkezett vagy lezárt raid |
| GET | `/raids/{id}/roster` | összeállítás: előnézet vagy mentett döntés | 404 |
| POST | `/raids/{id}/lock` | lezárás és mentés | 404, 409 hiányos vagy már lezárt raid |
| GET | `/stats/attendance` | padozási statisztika játékosonként | |
| GET | `/health` | állapot és karbantartási mód | |

Hibás bemenetre 422, karbantartás alatt minden írásra 503 a válasz. A hiba szövege a
`detail` mezőben van.

## 4. Karbantartás

A `maintenance` csomag a helyi gépről, a backendtől függetlenül fut.

```powershell
python -m maintenance check                                  # egyszeri ellenőrzés, sosem cserél
python -m maintenance run                                    # időzített ellenőrzés, engedély nélkül nem cserél
python -m maintenance run --approve-delete <dpg-azonosító>   # időzített ellenőrzés, cserével
python -m maintenance resume --approve-delete <dpg-azonosító>   # félbemaradt csere folytatása
```

- **Időzítés:** az APScheduler `CHECK_INTERVAL_MINUTES` percenként, `httpx.AsyncClient`
  hívással lekérdezi az aktív adatbázis állapotát és lejáratát. Csere akkor kell, ha
  elérkezett a `MAINTENANCE_AT` időpont (időzónával, pl. `2026-12-13T17:07:00+01:00`),
  vagy a lejáratig legfeljebb `RENEW_BEFORE_DAYS` nap van hátra. Elérhetetlen
  adatbázis vagy kapcsolódási hiba nem indít cserét. Egy már teljesített karbantartási
  időpont nem indít újabb cserét.
- **Engedélyezés:** a régi adatbázis csak akkor törölhető, ha az `--approve-delete`
  után pontosan az ő azonosítója áll.
- **Karbantartási mód:** a program a Render API-val `MAINTENANCE_MODE=true`-ra állítja
  a backendet, és újratelepíti. Ettől kezdve a backend minden írást 503-mal elutasít,
  az újratelepítés alatt is.
- **A csere lépései** (`maintenance/swap.py`): előfeltételek ellenőrzése → írások
  leállítása → végső mentés → próba-visszaállítás helyi Docker-adatbázisba → a régi
  példány törlése → új példány létrehozása (`free`, `frankfurt`, PostgreSQL 18) →
  visszaállítás és ellenőrzés → a backend átállítása (`DATABASE_URL`) → próbaírás →
  az új aktív példány rögzítése → írások engedélyezése.
- **Ellenőrzés visszaállítás után:** a séma, minden tábla tartalma (ujjlenyomattal,
  nem csak a sorok száma), a kapcsolatok, minden raidre a szabály eredménye, és hogy az
  új rekordok azonosítója nem ütközik.
- **Folytatás megszakadás után:** az állapot minden lépés után a
  `maintenance_state/state.json`-ba kerül, a `resume` onnan folytatja. Ha a régi
  példány törlése még nem indult el, az elejéről kezd, friss mentéssel. Ha az új
  példány létrehozása bizonytalan (időtúllépés), a program név alapján megkeresi. Ha
  nem találja, leáll, és csak a `--confirm-not-created` kapcsolóval hoz létre újat,
  miután a Render felületén ellenőrizted, hogy nincs ott.
- **Mentés:** a `backups/` mappában, `pg_dump` saját formátumában (`.dump`). Mellette
  egy `.json` fájl tárolja az elkészítés idejét, a forrás azonosítóját, a
  PostgreSQL-verziót, a fájl SHA-256 ujjlenyomatát és a várt tartalom leírását. A
  mentés nem kerül a Gitbe.
- **Napló:** `maintenance_state/maintenance.log`. Kapcsolati cím és jelszó nem kerül
  bele.

### A felhős cserepróba

A teljes napló: [maintenance_logs/swap-2026-12-13.txt](maintenance_logs/swap-2026-12-13.txt)

**Eredmény (2026. december 13.):** az ütemező percenként ellenőrzött, és a beállított
17:07-es időpontban magától indította a cserét. A mentés 20 játékost, 4 raidet, 25
karaktert, 58 összeállítás-sort és 77 jelentkezést tartalmazott. A próba- és az éles
visszaállítás is egyezett a forrással. A régi példány (`dpg-dcc6nb7avr4c7389anmg-a`)
törlődött, az új `dpg-dcfc6ubl550s738lptpg-a` lett. A backend az átállítás után
ugyanazt a tartalmat adta, a próbaírás sikerült. A csere kb. 8 percig tartott, ebből
kb. 3 percig nem volt adatbázis. A következő ellenőrzés már nem indított újabb cserét.

## 5. Ellenőrzések

A tesztek futtatása: `python -m pytest`

Kódstílus (PEP 8, 88 karakteres sorhossz, docstringek): `ruff check .` és
`ruff format --check .`, a beállítás a `ruff.toml`-ban van.

A tesztcsomag 20 tesztfüggvényből áll, a paraméterezett esetekkel együtt 42 tesztből:

- `tests/test_roster.py`: a szabály normál esete, határesete (item level pontosan a
  minimumon) és hibás bemenete;
- `tests/test_api.py`: integrációs tesztek a `TestClient`-tel, saját tesztadatbázissal;
- `tests/test_maintenance.py`: döntések, átmeneti hiba és korlátozott újrapróbálkozás,
  hiányzó, sérült vagy idegen mentés, törlési engedély, félbeszakadt és bizonytalan
  létrehozás, folytatás, egyszerre egy futás. A Render-hívások helyett előre megadott
  válaszok jönnek (`httpx.MockTransport`).

A GitHub Actions minden push és pull request után ugyanezt futtatja. A tesztek
SQLite-ot használnak, ezért a CI-ben nem kell külön adatbázis-szolgáltatás: minden
teszt saját, üres adatbázist kap. Valódi felhős erőforráshoz és titokhoz a tesztek nem
nyúlnak.

### Dokumentált hibajavítás

- **Tünet:** az `item-level-hatar` teszt elbukott ([sikertelen futás](https://github.com/motherofpugs/raidroaster/actions/runs/48145254527)).
- **Ok:** a `split_by_item_level` függvényben `>=` helyett `>` szerepelt, ezért a
  pontosan a minimumon lévő karakter is kiesett.
- **Javítás:** a feltétel újra `>=`.
- **Ellenőrzés:** a javítás után minden teszt sikeres ([sikeres futás](https://github.com/motherofpugs/raidroaster/actions/runs/48146781750)).

A hibát szándékosan idéztem elő a `ci-hibaproba` ágon, ami nincs telepítéshez kötve.

## 6. Tervezési döntések

### A padozás az előző 3 lezárt raidből számolódik, nem a mai dátumból

- **Probléma:** a padozás előnyét egy időablakból kell számolni.
- **Alternatíva:** az utolsó N nap vagy az összes eddigi padozás a mai dátumhoz képest.
- **Választás:** a raid saját időpontja előtti utolsó 3 lezárt raid (`BENCH_WINDOW`,
  `backend/repository.py`).
- **Indoklás:** így ugyanaz a raid bármikor ugyanazt az eredményt adja. Ez a
  visszaállítás ellenőrzésénél is fontos, mert ott a szabály eredményének egyeznie kell
  a forrással. Ritkán tartott raideknél sem évül el az előny.
- **Vállalt korlát:** a 3-as ablak rögzített, és ha utólag egy korábbi raidet zárnak
  le, a későbbi nyitott raidek előnézete változhat.

### Írás-tiltás a backendben, környezeti változóval

- **Probléma:** a csere alatt semmi nem kerülhet a régi adatbázisba, különben a mentés
  elavul.
- **Alternatíva:** a gombok elrejtése a Streamlit-felületen.
- **Választás:** a `MAINTENANCE_MODE` beállítás, amit minden író végpont ellenőriz
  (`require_writable`, 503).
- **Indoklás:** az API a felület nélkül is hívható, ezért a védelemnek a backendben a
  helye. A Render beállítása az újratelepítés után is megmarad.
- **Vállalt korlát:** a be- és kikapcsolás újratelepítést igényel, ami kb. 1–2 perc.

### Próbaírás karbantartás alatt

- **Probléma:** igazolni kell, hogy az új adatbázis írható, és a backend tényleg azt
  használja, de közben a normál írásoknak tiltva kell maradniuk.
- **Alternatíva:** az írás ideiglenes engedélyezése, vagy egy külön, csak
  karbantartáshoz használt végpont.
- **Választás:** a vezérlő közvetlenül az új adatbázisba ír egy próbajátékost, a
  backend olvasó végpontján (`/stats/attendance`) ellenőrzi, hogy látja, majd törli.
- **Indoklás:** a tiltás végig érvényben marad, és nem kell hitelesítés nélküli
  karbantartó végpont.
- **Vállalt korlát:** a próbasor pár másodpercig látszik a statisztikában, és a
  vezérlőnek közvetlenül el kell érnie az adatbázist.

## 7. Források és AI-használat

- **AI:** Claude (Claude Code a VS Code-ban). Erre használtam: a munka fázisokra
  bontása, kódjavaslatok, tesztek, hibakeresés, magyarázatok és docstringek
  megfogalmazása.
- **Ellenőrzés:** minden részt helyben futtattam és kipróbáltam, a teszteket helyben
  és a CI-ben is lefuttattam, a felületet kézzel végigpróbáltam. A karbantartó
  programot először helyi PostgreSQL-konténerekkel próbáltam ki, és az éles csere előtt
  a valódi felhős adatbázis mentését és visszaállítását is ellenőriztem. Titkot nem
  adtam át AI-eszköznek. Egy API-kulcs egyszer véletlenül a beszélgetésbe került, ezt
  azonnal visszavontam, és újat hoztam létre.
- **Dokumentáció:** FastAPI, SQLAlchemy 2, Pydantic, Streamlit, APScheduler, httpx, a
  Render API dokumentációja (https://api-docs.render.com) és a PostgreSQL `pg_dump` és
  `pg_restore` leírása.
- **Adatok:** saját, fiktív mintaadat (`backend/seed.py`).
- **Választható bővítés:** nem készült, remélem, hogy lesz időm rá.