# RaidRoster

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