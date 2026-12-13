from collections.abc import Callable
from datetime import date, datetime, time, timedelta
from zoneinfo import ZoneInfo

import api_client
import pandas as pd
import streamlit as st

LOCAL_ZONE = ZoneInfo("Europe/Budapest")
ROLE_NAMES = {"tank": "Tank", "healer": "Healer", "dps": "DPS"}
ROLE_FIELDS = {"tank": "tanks", "healer": "healers", "dps": "dps"}
REASON_NAMES = {"role_full": "Betelt a szerep", "low_item_level": "Alacsony item level"}

load_raids = st.cache_data(ttl=30, show_spinner=False)(api_client.get_raids)
load_characters = st.cache_data(ttl=30, show_spinner=False)(api_client.get_characters)
load_roster = st.cache_data(ttl=30, show_spinner=False)(api_client.get_roster)
load_attendance = st.cache_data(ttl=30, show_spinner=False)(api_client.get_attendance)


def save(action: Callable, *args, success: str) -> None:
    """Elvégzi a módosítást, majd friss adatokkal újrafuttatja az oldalt."""
    try:
        with st.spinner("Mentés..."):
            action(*args)
    except api_client.ApiError as error:
        st.error(str(error))
        return
    st.cache_data.clear()
    st.session_state["message"] = success
    st.rerun()


def raid_label(raid: dict) -> str:
    """A raid neve, azonosítója és helyi ideje."""
    starts_at = datetime.fromisoformat(raid["scheduled_at"]).astimezone(LOCAL_ZONE)
    return f"{raid['name']} – {starts_at:%Y.%m.%d. %H:%M} (azonosító: {raid['id']})"


def members_table(members: list[dict], *, with_reason: bool = False) -> pd.DataFrame:
    """Táblázat az összeállítás tagjairól."""
    rows = []
    for member in members:
        row = {
            "Karakter": member["character_name"],
            "Játékos": member["player_name"],
            "Szerep": ROLE_NAMES[member["role"]],
            "Item level": member["item_level"],
            "Korábbi padozás": member["benched_count"],
        }
        if with_reason:
            row["Ok"] = REASON_NAMES[member["bench_reason"]]
        rows.append(row)
    return pd.DataFrame(rows)


def show_roster(roster: dict) -> None:
    """Betöltöttség, összeállítás, pad és lezárás."""
    raid, missing = roster["raid"], roster["missing"]
    for column, (role, name) in zip(st.columns(3), ROLE_NAMES.items(), strict=True):
        needed = raid[ROLE_FIELDS[role]]
        column.metric(name, f"{needed - missing[role]} / {needed}")

    if raid["status"] == "locked":
        st.info("Ez a raid le van zárva, az összeállítás végleges.")
    elif roster["can_start"]:
        st.success("Minden szerep betöltve, a raid indítható.")
    else:
        shortage = ", ".join(
            f"{n} {ROLE_NAMES[role]}" for role, n in missing.items() if n
        )
        st.warning(f"A raid még nem indítható, hiányzik: {shortage}.")

    st.subheader("Kiválasztottak")
    if roster["selected"]:
        st.dataframe(members_table(roster["selected"]), hide_index=True)
    else:
        st.info("Még nincs kiválasztott játékos.")

    st.subheader("Padon ülők")
    if roster["benched"]:
        st.dataframe(
            members_table(roster["benched"], with_reason=True), hide_index=True
        )
    else:
        st.info("Senki sem ül a padon.")

    if raid["status"] == "open":
        show_lock(raid, can_start=roster["can_start"])


def show_lock(raid: dict, *, can_start: bool) -> None:
    """Lezárás megerősítéssel."""
    st.subheader("Lezárás")
    confirmed = st.checkbox(
        "Biztosan lezárom, utána már nem lehet jelentkezni.",
        key=f"confirm_{raid['id']}",
        disabled=not can_start,
    )
    if st.button(
        "Raid lezárása", type="primary", disabled=not (can_start and confirmed)
    ):
        save(api_client.lock_raid, raid["id"], success="A raid lezárva.")


def show_signup(roster: dict, characters: list[dict]) -> None:
    """Jelentkezés azokkal, akik még nem jelentkeztek."""
    raid = roster["raid"]
    if raid["status"] != "open":
        st.info("Ez a raid már le van zárva, nem lehet rá jelentkezni.")
        return
    signed_up = {
        member["player_name"] for member in roster["selected"] + roster["benched"]
    }
    available = {c["id"]: c for c in characters if c["player_name"] not in signed_up}
    if not available:
        st.info("Már minden játékos jelentkezett.")
        return

    def character_label(character_id: int) -> str:
        c = available[character_id]
        role = ROLE_NAMES[c["role"]]
        return f"{c['name']} ({c['player_name']}) – {role}, {c['item_level']}"

    with st.form("signup"):
        character_id = st.selectbox("Karakter", available, format_func=character_label)
        submitted = st.form_submit_button("Jelentkezés")
    if submitted:
        save(
            api_client.create_signup,
            raid["id"],
            character_id,
            success="Jelentkezés rögzítve.",
        )


def show_new_raid() -> None:
    """Új raid felvétele."""
    with st.form("new_raid"):
        name = st.text_input("Név", max_chars=100)
        left, right = st.columns(2)
        day = left.date_input("Nap", date.today() + timedelta(days=7))
        hour = right.time_input("Kezdés (magyar idő)", time(20, 0))
        columns = st.columns(4)
        payload = {
            "tanks": columns[0].number_input("Tank", 0, 40, 2),
            "healers": columns[1].number_input("Healer", 0, 40, 3),
            "dps": columns[2].number_input("DPS", 0, 40, 8),
            "min_item_level": columns[3].number_input(
                "Min. item level", 0, 10_000, 600
            ),
        }
        submitted = st.form_submit_button("Raid létrehozása")
    if not submitted:
        return
    if not name.strip():
        st.error("Adj nevet a raidnek.")
        return
    starts_at = datetime.combine(day, hour, tzinfo=LOCAL_ZONE)
    payload |= {"name": name, "scheduled_at": starts_at.isoformat()}
    save(api_client.create_raid, payload, success="A raid létrejött.")


def show_statistics(attendance: list[dict], characters: list[dict]) -> None:
    """Padozások játékosonként és a karakterek szerepeloszlása."""
    st.subheader("Ki hányszor ült a padon?")
    st.caption(
        "Az összes lezárt raid alapján, a fent kiválasztott raidtől függetlenül."
    )
    frame = pd.DataFrame(attendance).rename(
        columns={
            "player_name": "Játékos",
            "selected": "Bekerült",
            "benched_role_full": "Betelt a szerep",
            "benched_low_item_level": "Alacsony item level",
        }
    )
    if frame.empty:
        st.info("Még nincs statisztika.")
    else:
        reasons = list(REASON_NAMES.values())
        st.bar_chart(frame, x="Játékos", y=reasons, y_label="Alkalom")
        st.dataframe(frame[["Játékos", "Bekerült", *reasons]], hide_index=True)

    st.subheader("Karakterek szerepenként")
    if characters:
        roles = pd.Series([ROLE_NAMES[c["role"]] for c in characters], name="Szerep")
        st.bar_chart(roles.value_counts(), y_label="Karakter")
    else:
        st.info("Még nincs karakter.")


def main() -> None:
    """Betölti az adatokat, és kirajzolja az oldalt."""
    st.set_page_config(page_title="RaidRoster", page_icon="⚔️", layout="wide")
    st.title("RaidRoster")
    if message := st.session_state.pop("message", None):
        st.success(message)

    try:
        with st.spinner("Betöltés... Ha a backend alszik, ez akár egy perc is lehet."):
            raids = load_raids()
            characters = load_characters()
            attendance = load_attendance()
            labels = {raid["id"]: raid_label(raid) for raid in raids}
            roster = None
            if labels:
                raid_id = st.selectbox(
                    "Raid", labels, format_func=labels.get, key="raid_id"
                )
                roster = load_roster(raid_id)
    except api_client.ApiError as error:
        st.error(str(error))
        st.button("Újrapróbálom")
        st.stop()

    roster_tab, signup_tab, new_raid_tab, statistics_tab = st.tabs(
        ["Összeállítás", "Jelentkezés", "Új raid", "Statisztika"]
    )
    if roster is None:
        roster_tab.info("Még nincs raid.")
        signup_tab.info("Még nincs raid.")
    else:
        with roster_tab:
            show_roster(roster)
        with signup_tab:
            show_signup(roster, characters)
    with new_raid_tab:
        show_new_raid()
    with statistics_tab:
        show_statistics(attendance, characters)


main()
