# RaidRoster

## Felhős elérés

- Felület: https://raidroaster.streamlit.app/
- Backend: https://raidroaster-api.onrender.com (API-dokumentáció: https://raidroaster-api.onrender.com/docs)

**Üzemeltetési korlátok:** a Render ingyenes backendje 15 perc tétlenség után leáll,
ezért az első kérés kb. egy percig tarthat. Az ingyenes PostgreSQL-példány a létrehozása
után 30 nappal lejár, ezért a karbantartó program időben új példányra cseréli.

## Ellenőrzések

A tesztek futtatása: `python -m pytest`

A GitHub Actions minden push és pull request után ugyanezt futtatja. A tesztek
SQLite-ot használnak, ezért a CI-ben nem kell külön adatbázis-szolgáltatás: minden
teszt saját, üres adatbázist kap.

### Dokumentált hibajavítás

- **Tünet:** az `item-level-hatar` teszt elbukott ([sikertelen futás](https://github.com/motherofpugs/raidroaster/actions/runs/48145254527)).
- **Ok:** a `split_by_item_level` függvényben `>=` helyett `>` szerepelt, ezért a
  pontosan a minimumon lévő karakter is kiesett.
- **Javítás:** a feltétel újra `>=`.
- **Ellenőrzés:** a javítás után minden teszt sikeres ([sikeres futás](https://github.com/motherofpugs/raidroaster/actions/runs/48146781750)).

A hibát szándékosan idéztem elő a `ci-hibaproba` ágon, ami nincs telepítéshez kötve.