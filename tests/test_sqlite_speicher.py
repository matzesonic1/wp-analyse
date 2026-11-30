"""Tests für Persistenz, Aktualisierung und Zeitraumabfragen des SQLite-Speichers."""

import json
import sqlite3
import threading
from contextlib import closing
from datetime import UTC, datetime
from types import MappingProxyType

import pandas as pd
import pytest

from wpanalyse.models import Stoerung, WartungReparatur
from wpanalyse.speicher import SQLiteSpeicher


def test_initialisierung_wartet_auf_schreibtransaktion(tmp_path, monkeypatch):
    """Ein zweiter Speicher wartet auf den Schreibenden und erhält dessen Daten."""
    pfad = tmp_path / "konkurrenz.sqlite"
    zeit = pd.Timestamp("2026-01-01T00:00:00Z")
    with SQLiteSpeicher(pfad) as schreiber:
        schreiber._verbindung.execute("BEGIN IMMEDIATE")
        schreiber._speichere_spalten(["vorlauf_c"])
        schreiber._speichere_zeile(zeit.value, {"vorlauf_c": 32.5}, None)
        begonnen = threading.Event()
        beendet = threading.Event()
        ergebnis = []
        connect = sqlite3.connect

        def connect_mit_trace(*args, **kwargs):
            verbindung = connect(*args, **kwargs)
            verbindung.set_trace_callback(
                lambda sql: begonnen.set() if sql.upper().startswith("BEGIN") else None
            )
            return verbindung

        monkeypatch.setattr(sqlite3, "connect", connect_mit_trace)

        def oeffnen():
            try:
                with SQLiteSpeicher(pfad) as leser:
                    ergebnis.append(leser.lese(zeit, zeit + pd.Timedelta(minutes=1)))
            except Exception as fehler:  # noqa: BLE001 - Fehler im Hauptthread prüfen.
                ergebnis.append(fehler)
            finally:
                beendet.set()

        thread = threading.Thread(target=oeffnen)
        thread.start()
        try:
            assert begonnen.wait(3), "Die Initialisierung wurde nicht gestartet"
            assert not beendet.wait(0.3), f"Initialisierung wartete nicht: {ergebnis!r}"
        finally:
            schreiber._verbindung.commit()
            thread.join(6)

    assert not thread.is_alive()
    assert len(ergebnis) == 1
    assert not isinstance(ergebnis[0], Exception), repr(ergebnis[0])
    assert ergebnis[0]["vorlauf_c"].tolist() == [32.5]


def test_konkurrierendes_speichern_verliert_keine_spaltenmetadaten(tmp_path):
    """Ein wartender Schreiber übernimmt auch die Spalten des ersten Schreibers."""
    pfad = tmp_path / "spalten.sqlite"
    bereit = threading.Event()
    starten = threading.Event()
    begonnen = threading.Event()
    beendet = threading.Event()
    fehler = []
    zeit = pd.Timestamp("2026-01-01T00:00:00Z")

    def speichern():
        try:
            with SQLiteSpeicher(pfad) as zweiter:
                zweiter._verbindung.set_trace_callback(
                    lambda sql: begonnen.set()
                    if sql.upper().startswith(("BEGIN", "SELECT WERT FROM METADATEN"))
                    else None
                )
                bereit.set()
                if not starten.wait(5):
                    raise TimeoutError("Der Test hat den zweiten Schreiber nicht gestartet.")
                zweiter.speichern(pd.DataFrame({"ruecklauf_c": [25.0]}, index=[zeit]))
        except Exception as exc:  # noqa: BLE001 - Fehler im Hauptthread prüfen.
            fehler.append(exc)
            bereit.set()
        finally:
            beendet.set()

    with SQLiteSpeicher(pfad) as erster:
        thread = threading.Thread(target=speichern)
        thread.start()
        try:
            assert bereit.wait(3)
            assert not fehler, repr(fehler)
            erster._verbindung.execute("BEGIN IMMEDIATE")
            erster._speichere_spalten(["vorlauf_c"])
            erster._speichere_zeile(
                (zeit - pd.Timedelta(minutes=1)).value, {"vorlauf_c": 32.5}, None
            )
            starten.set()
            assert begonnen.wait(3)
            assert not beendet.wait(0.3), f"Speichern wartete nicht: {fehler!r}"
        finally:
            starten.set()
            erster._verbindung.commit()
            thread.join(6)

        assert not thread.is_alive()
        assert not fehler, repr(fehler)
        daten = erster.lese(zeit - pd.Timedelta(minutes=1), zeit + pd.Timedelta(minutes=1))
        assert set(daten.columns) == {"vorlauf_c", "ruecklauf_c"}
        assert daten["vorlauf_c"].iloc[0] == 32.5
        assert daten["ruecklauf_c"].iloc[1] == 25.0


def test_initialisierung_meldet_anhaltende_sperre_und_schliesst_verbindung(tmp_path, monkeypatch):
    """Nach Ablauf der Wartezeit bleibt die Transaktion erhalten und der Fehler sichtbar."""
    pfad = tmp_path / "timeout.sqlite"
    connect = sqlite3.connect
    verbindungen = []
    with SQLiteSpeicher(pfad) as schreiber:
        schreiber._verbindung.execute("BEGIN IMMEDIATE")
        schreiber._speichere_spalten(["vorlauf_c"])

        def connect_mit_timeout(*args, **kwargs):
            kwargs["timeout"] = 0.1
            verbindung = connect(*args, **kwargs)
            verbindungen.append(verbindung)
            return verbindung

        monkeypatch.setattr(sqlite3, "connect", connect_mit_timeout)
        with pytest.raises(sqlite3.OperationalError, match="locked"):
            SQLiteSpeicher(pfad)
        assert schreiber._verbindung.execute(
            "SELECT wert FROM metadaten WHERE schluessel = 'spalten'"
        ).fetchone() is not None
        schreiber._verbindung.commit()

    assert len(verbindungen) == 1
    with pytest.raises(sqlite3.ProgrammingError, match="closed"):
        verbindungen[0].execute("SELECT 1")
    with closing(connect(pfad)) as pruefung:
        assert json.loads(pruefung.execute("SELECT wert FROM metadaten").fetchone()[0]) == [
            "vorlauf_c"
        ]


def test_speichern_meldet_anhaltende_sperre_ohne_teilweise_aenderungen(tmp_path):
    """Ein fehlgeschlagener Schreibversuch verändert weder Messwerte noch Metadaten."""
    pfad = tmp_path / "schreibsperre.sqlite"
    zeit = pd.Timestamp("2026-01-01T00:00:00Z")
    with SQLiteSpeicher(pfad) as erster, SQLiteSpeicher(pfad) as zweiter:
        zweiter._verbindung.execute("PRAGMA busy_timeout = 100")
        erster._verbindung.execute("BEGIN IMMEDIATE")
        erster._speichere_spalten(["vorlauf_c"])
        erster._speichere_zeile(zeit.value, {"vorlauf_c": 32.5}, None)
        with pytest.raises(sqlite3.OperationalError, match="locked"):
            zweiter.speichern(pd.DataFrame({"ruecklauf_c": [25.0]}, index=[zeit]))
        assert not zweiter._verbindung.in_transaction
        erster._verbindung.commit()
        daten = zweiter.lese(zeit, zeit + pd.Timedelta(minutes=1))
        assert list(daten.columns) == ["vorlauf_c"]
        assert daten["vorlauf_c"].tolist() == [32.5]
        zweiter.speichern(pd.DataFrame({"ruecklauf_c": [25.0]}, index=[zeit]))


def test_fehlgeschlagene_migration_rollt_vollstaendig_zurueck(tmp_path):
    """Eine fehlerhafte alte Zeile lässt auch bereits migrierte Zeilen unberührt."""
    pfad = tmp_path / "migration.sqlite"
    with closing(sqlite3.connect(pfad)) as verbindung, verbindung:
        verbindung.execute(
            "CREATE TABLE messwerte (zeit_ns INTEGER PRIMARY KEY, daten TEXT NOT NULL)"
        )
        verbindung.executemany(
            "INSERT INTO messwerte VALUES (?, ?)",
            [(1, '{"vorlauf_c": 32.5}'), (2, "ungueltiges JSON")],
        )

    with pytest.raises(json.JSONDecodeError):
        SQLiteSpeicher(pfad)

    with closing(sqlite3.connect(pfad)) as verbindung:
        assert verbindung.execute("SELECT zeit_ns, daten FROM messwerte ORDER BY zeit_ns").fetchall() == [
            (1, '{"vorlauf_c": 32.5}'),
            (2, "ungueltiges JSON"),
        ]
        assert verbindung.execute(
            "SELECT name FROM sqlite_master WHERE type = 'table' AND name = 'messwert'"
        ).fetchone() is None


def test_migration_wartet_auf_alte_schreibtransaktion(tmp_path, monkeypatch):
    """Die Migration übernimmt auch die während des Wartens bestätigten alten Daten."""
    pfad = tmp_path / "altes_schema.sqlite"
    zeit = pd.Timestamp("2026-03-01T12:00:00Z")
    begonnen = threading.Event()
    beendet = threading.Event()
    ergebnis = []
    connect = sqlite3.connect
    with closing(connect(pfad)) as alt:
        alt.execute("CREATE TABLE messwerte (zeit_ns INTEGER PRIMARY KEY, daten TEXT NOT NULL)")
        alt.execute("BEGIN IMMEDIATE")
        alt.execute("INSERT INTO messwerte VALUES (?, ?)", (zeit.value, '{"vorlauf_c": 34.5}'))

        def connect_mit_trace(*args, **kwargs):
            verbindung = connect(*args, **kwargs)
            verbindung.set_trace_callback(
                lambda sql: begonnen.set() if sql.upper().startswith("BEGIN") else None
            )
            return verbindung

        monkeypatch.setattr(sqlite3, "connect", connect_mit_trace)

        def migrieren():
            try:
                with SQLiteSpeicher(pfad) as speicher:
                    ergebnis.append(speicher.lese(zeit, zeit + pd.Timedelta(minutes=1)))
            except Exception as exc:  # noqa: BLE001 - Fehler im Hauptthread prüfen.
                ergebnis.append(exc)
            finally:
                beendet.set()

        thread = threading.Thread(target=migrieren)
        thread.start()
        try:
            assert begonnen.wait(3)
            assert not beendet.wait(0.3), f"Migration wartete nicht: {ergebnis!r}"
        finally:
            alt.commit()
            thread.join(6)

    assert not thread.is_alive()
    assert len(ergebnis) == 1
    assert not isinstance(ergebnis[0], Exception), repr(ergebnis[0])
    assert ergebnis[0]["vorlauf_c"].tolist() == [34.5]
    with closing(connect(pfad)) as verbindung:
        assert verbindung.execute(
            "SELECT name FROM sqlite_master WHERE type = 'table' AND name = 'messwerte'"
        ).fetchone() is None


def test_speichert_und_laesst_zeitraum_mit_utc_index(tmp_path):
    """Messwerte bleiben nach erneutem Öffnen samt UTC-Index und fehlenden Werten erhalten."""
    pfad = tmp_path / "messwerte.sqlite"
    zeit = pd.date_range("2026-01-01", periods=3, freq="min", tz="UTC")
    df = pd.DataFrame(
        {"vorlauf_c": [32.5, None, 34.0], "verdichter_an": [True, False, True]},
        index=zeit,
    )

    with SQLiteSpeicher(pfad) as speicher:
        speicher.speichern(df)
    with SQLiteSpeicher(pfad) as speicher:
        ergebnis = speicher.lese(
            datetime(2026, 1, 1, 0, 1, tzinfo=UTC),
            datetime(2026, 1, 1, 0, 3, tzinfo=UTC),
        )

    assert ergebnis.index.equals(zeit[1:3])
    assert ergebnis.index.tz == UTC
    assert ergebnis["vorlauf_c"].iloc[0] != ergebnis["vorlauf_c"].iloc[0]
    assert ergebnis["verdichter_an"].tolist() == [False, True]


def test_speichern_aktualisiert_doppelten_zeitstempel(tmp_path):
    """Ein erneut gespeicherter Zeitstempel ersetzt den vorhandenen Datensatz."""
    with SQLiteSpeicher(tmp_path / "messwerte.sqlite") as speicher:
        zeit = pd.date_range("2026-01-01", periods=1, tz="UTC")
        speicher.speichern(pd.DataFrame({"vorlauf_c": [30.0]}, index=zeit))
        speicher.speichern(pd.DataFrame({"vorlauf_c": [31.0]}, index=zeit))

        ergebnis = speicher.lese(zeit[0], zeit[0] + pd.Timedelta(minutes=1))

    assert ergebnis["vorlauf_c"].tolist() == [31.0]


def test_laden_leerer_zeitraum_bewahrt_spalten_und_utc_index(tmp_path):
    """Auch ein leerer Lesezeitraum behält bekannte Spalten und UTC-Zeitzone."""
    with SQLiteSpeicher(tmp_path / "messwerte.sqlite") as speicher:
        speicher.speichern(pd.DataFrame(columns=["vorlauf_c"], index=pd.DatetimeIndex([], tz="UTC")))

        ergebnis = speicher.lese(
            datetime(2026, 1, 1, tzinfo=UTC),
            datetime(2026, 1, 2, tzinfo=UTC),
        )

    assert ergebnis.empty
    assert list(ergebnis.columns) == ["vorlauf_c"]
    assert ergebnis.index.tz == UTC


def test_migriert_json_zeilen_und_spalten_transaktional_nach_standard(tmp_path):
    """Alte JSON-Messungen und ihre Spaltennamen bleiben nach Schemawechsel erhalten."""
    pfad = tmp_path / "alt.sqlite"
    zeit_ns = pd.Timestamp("2026-03-01T12:00:00Z").value
    with sqlite3.connect(pfad) as verbindung:
        verbindung.execute("CREATE TABLE messwerte (zeit_ns INTEGER PRIMARY KEY, daten TEXT NOT NULL)")
        verbindung.execute(
            "CREATE TABLE metadaten (schluessel TEXT PRIMARY KEY, wert TEXT NOT NULL)"
        )
        verbindung.execute(
            "INSERT INTO messwerte VALUES (?, ?)",
            (zeit_ns, json.dumps({"vorlauf_c": 34.5, "unbekannt": "unverändert"})),
        )
        verbindung.execute(
            "INSERT INTO metadaten VALUES ('spalten', ?)", (json.dumps(["vorlauf_c", "unbekannt"]),)
        )

    with SQLiteSpeicher(pfad, anlage_id="andere") as speicher:
        assert speicher.lese(
            datetime(2026, 3, 1, tzinfo=UTC), datetime(2026, 3, 2, tzinfo=UTC)
        ).empty
    with SQLiteSpeicher(pfad) as speicher:
        ergebnis = speicher.lese(
            datetime(2026, 3, 1, tzinfo=UTC), datetime(2026, 3, 2, tzinfo=UTC)
        )
        assert ergebnis.iloc[0].to_dict() == {
            "vorlauf_c": 34.5,
            "unbekannt": "unverändert",
        }
        assert speicher._verbindung.execute(
            "SELECT name FROM sqlite_master WHERE type = 'table' AND name = 'messwerte'"
        ).fetchone() is None


def test_gleicher_zeitpunkt_ist_pro_anlage_unabhaengig(tmp_path):
    """Mehrere Anlagen können denselben UTC-Zeitpunkt mit unterschiedlichen Werten besitzen."""
    pfad = tmp_path / "mehrere.sqlite"
    zeit = pd.date_range("2026-04-01", periods=1, tz="UTC")
    for anlage, temperatur in (("haus-a", 30.0), ("haus-b", 40.0)):
        with SQLiteSpeicher(pfad, anlage_id=anlage) as speicher:
            speicher.speichern(pd.DataFrame({"vorlauf_c": [temperatur]}, index=zeit))

    with SQLiteSpeicher(pfad, anlage_id="haus-a") as speicher_a:
        assert speicher_a.lese(zeit[0], zeit[0] + pd.Timedelta(minutes=1))["vorlauf_c"].tolist() == [30]
    with SQLiteSpeicher(pfad, anlage_id="haus-b") as speicher_b:
        assert speicher_b.lese(zeit[0], zeit[0] + pd.Timedelta(minutes=1))["vorlauf_c"].tolist() == [40]


def test_typisierte_felder_und_unbekannte_quellfelder(tmp_path):
    """Bekannte Felder sind typisiert und nicht zugeordnete Felder bleiben roh erhalten."""
    zeit = pd.date_range("2026-05-01", periods=1, tz="UTC")
    with SQLiteSpeicher(tmp_path / "felder.sqlite") as speicher:
        speicher.speichern(
            pd.DataFrame(
                {"verdichter_an": [True], "verdichter_hz": [42.5], "error_nr0": ["E17"]},
                index=zeit,
            )
        )
        ergebnis = speicher.lese(zeit[0], zeit[0] + pd.Timedelta(minutes=1))
        datenbankwerte = speicher._verbindung.execute(
            "SELECT verdichter_an, verdichter_hz, rohfelder_json FROM messwert"
        ).fetchone()

    assert ergebnis.iloc[0].to_dict() == {
        "verdichter_an": True,
        "verdichter_hz": 42.5,
        "error_nr0": "E17",
    }
    assert datenbankwerte == (1, 42.5, '{"error_nr0": "E17"}')


def test_raumwerte_werden_relational_und_kompatibel_gelesen(tmp_path):
    """Raumtemperaturen und optionale Sollwerte sind relational lesbar."""
    zeit = pd.date_range("2026-06-01", periods=2, freq="min", tz="UTC")
    with SQLiteSpeicher(tmp_path / "raeume.sqlite") as speicher:
        speicher.speichern(
            pd.DataFrame({"raum_wohnzimmer_c": [20.0, None], "vorlauf_c": [30, 31]}, index=zeit),
            raum_soll_c={"wohnzimmer": 21.0},
        )

        kompatibel = speicher.lese(zeit[0], zeit[1] + pd.Timedelta(minutes=1))
        raumwerte = speicher.lese_raum_messwerte(zeit[0], zeit[1] + pd.Timedelta(minutes=1))

    assert kompatibel["raum_wohnzimmer_c"].iloc[0] == 20.0
    assert pd.isna(kompatibel["raum_wohnzimmer_c"].iloc[1])
    assert raumwerte["raum_name"].tolist() == ["wohnzimmer", "wohnzimmer"]
    assert raumwerte["soll_c"].tolist() == [21.0, 21.0]
    assert pd.isna(raumwerte["raum_c"].iloc[1])


def test_raum_schnittstelle_speichert_sollwerte_zeitbezogen_und_kompatibel(tmp_path):
    """Zwei Räume behalten fehlende Werte und die je Schreibvorgang gültigen Sollwerte."""
    zeiten = pd.date_range("2026-06-01", periods=3, freq="min", tz="Europe/Berlin")
    daten = pd.DataFrame(
        {
            "vorlauf_c": [30.0, 31.0, 32.0],
            "raum_wohnzimmer_c": [20.0, None, 21.0],
            "raum_buero_c": [None, 19.0, 19.5],
        },
        index=zeiten,
    )
    von, bis = zeiten[0], zeiten[-1] + pd.Timedelta(minutes=1)
    pfad = tmp_path / "raum_schnittstelle.sqlite"
    with SQLiteSpeicher(pfad) as speicher:
        speicher.speichern(daten)
        speicher.speichere_raeume(
            daten.iloc[:2], MappingProxyType({"wohnzimmer": 21.0, "buero": 20.0})
        )
        speicher.speichere_raeume(daten.iloc[2:], {"wohnzimmer": 22.0})

    with SQLiteSpeicher(pfad) as speicher:
        raeume = speicher.lese_raeume(von, bis)
        kompatibel = speicher.lese(von, bis)
        pd.testing.assert_frame_equal(raeume, speicher.lese_raum_messwerte(von, bis))
        assert speicher.lese_raeume(bis, bis + pd.Timedelta(minutes=1)).index.tz == UTC

    assert raeume.index.equals(zeiten.tz_convert("UTC").repeat(2))
    assert raeume["raum_name"].tolist() == ["buero", "wohnzimmer"] * 3
    assert pd.isna(raeume["raum_c"].iloc[0])
    assert pd.isna(raeume["raum_c"].iloc[3])
    assert raeume["soll_c"].iloc[:4].tolist() == [20.0, 21.0, 20.0, 21.0]
    assert pd.isna(raeume["soll_c"].iloc[4])
    assert raeume["soll_c"].iloc[5] == 22.0
    erwarteter_index = pd.DatetimeIndex(
        zeiten.tz_convert("UTC").astype("datetime64[ns, UTC]"), freq=None
    )
    pd.testing.assert_frame_equal(kompatibel, daten.set_axis(erwarteter_index))


def test_raeume_schreiben_erhaelt_andere_werte_und_ist_anlagengetrennt(tmp_path):
    """Einzelne Raumspalten aktualisieren weder andere Räume noch allgemeine Messwerte."""
    zeit = pd.date_range("2026-06-01", periods=1, tz="UTC")
    ende = zeit[0] + pd.Timedelta(minutes=1)
    pfad = tmp_path / "raum_update.sqlite"
    with SQLiteSpeicher(pfad, "a") as speicher:
        speicher.speichern(
            pd.DataFrame(
                {"vorlauf_c": [30.0], "raum_buero_c": [19.0]}, index=zeit
            ),
            raum_soll_c={"buero": 20.0},
        )
        speicher.speichere_raeume(
            pd.DataFrame({"raum_wohnzimmer_c": [None], "vorlauf_c": [99.0]}, index=zeit)
        )
        raeume = speicher.lese_raeume(zeit[0], ende)
        assert raeume["raum_name"].tolist() == ["buero", "wohnzimmer"]
        assert raeume["soll_c"].iloc[0] == 20.0
        assert pd.isna(raeume["raum_c"].iloc[1])
        assert pd.isna(raeume["soll_c"].iloc[1])
        assert speicher.lese(zeit[0], ende)["vorlauf_c"].iloc[0] == 30.0

    with SQLiteSpeicher(pfad, "b") as speicher:
        speicher.speichere_raeume(pd.DataFrame({"raum_buero_c": [18.0]}, index=zeit))
        assert speicher.lese_raeume(zeit[0], ende)["raum_c"].tolist() == [18.0]
        assert speicher.lese(zeit[0], ende)["raum_buero_c"].tolist() == [18.0]
    with SQLiteSpeicher(pfad, "a") as speicher:
        assert len(speicher.lese_raeume(zeit[0], ende)) == 2
        assert speicher.lese_raeume(zeit[0], zeit[0]).empty


def test_stoerung_und_wartung_werden_ohne_diagnose_round_trip_gespeichert(tmp_path):
    """Rohcode und bestätigte Wartungsdaten bleiben unverändert und im Zeitraum filterbar."""
    start = datetime(2026, 7, 1, tzinfo=UTC)
    stoerung = Stoerung("stoerung-1", start, start.replace(hour=1), "E123", "Rohtext", "api")
    wartung = WartungReparatur("wartung-1", start, "Filter gereinigt", "Filter", "Verschmutzung", "service")
    with SQLiteSpeicher(tmp_path / "ereignisse.sqlite") as speicher:
        speicher.speichern_stoerung(stoerung)
        speicher.speichern_wartung_reparatur(wartung)

        assert speicher.lese_stoerungen(start, start.replace(hour=2)) == [stoerung]
        assert speicher.lese_wartung_reparaturen(start, start.replace(hour=2)) == [wartung]
        assert speicher.lese_stoerungen(start.replace(hour=1), start.replace(hour=2)) == []


def test_neue_ereignis_methoden_erhalten_rohwerte_zeitstempel_und_none(tmp_path):
    """Die Kurzformen speichern Codes, Rohtexte, Zeitstempel und fehlende optionale Werte."""
    beginn = datetime(2026, 8, 3, 10, 11, 12, 345678, tzinfo=UTC)
    stoerung = Stoerung(
        "stoerung-roh",
        beginn,
        None,
        " E-17 \n",
        "Unveränderter Rohtext\nmit zweiter Zeile",
        None,
    )
    wartung = WartungReparatur(
        "wartung-roh", beginn, "Notiz ohne Normalisierung\n", None, None, None
    )

    with SQLiteSpeicher(tmp_path / "ereignisse-roh.sqlite") as speicher:
        speicher.speichere_stoerung(stoerung)
        speicher.speichere_wartung(wartung)

        assert speicher.lese_stoerungen(beginn, beginn.replace(day=4)) == [stoerung]
        assert speicher.lese_wartung_reparaturen(beginn, beginn.replace(day=4)) == [wartung]


def test_ereignis_upsert_aktualisiert_stabile_id_ohne_duplikat(tmp_path):
    """Wiederholtes Speichern derselben ID aktualisiert den Datensatz statt ihn zu duplizieren."""
    beginn = datetime(2026, 9, 1, tzinfo=UTC)
    stoerung = Stoerung("stoerung-upsert", beginn, None, "E1", "alt", "api")
    stoerung_aktualisiert = Stoerung(
        "stoerung-upsert", beginn.replace(hour=1), None, "E2", "neu", "api"
    )
    wartung = WartungReparatur("wartung-upsert", beginn, "alt", "Pumpe")
    wartung_aktualisiert = WartungReparatur(
        "wartung-upsert", beginn.replace(hour=1), "neu", "Verdichter"
    )

    with SQLiteSpeicher(tmp_path / "ereignisse-upsert.sqlite") as speicher:
        speicher.speichere_stoerung(stoerung)
        speicher.speichere_stoerung(stoerung_aktualisiert)
        speicher.speichere_wartung(wartung)
        speicher.speichere_wartung(wartung_aktualisiert)

        bis = beginn.replace(day=2)
        assert speicher.lese_stoerungen(beginn, bis) == [stoerung_aktualisiert]
        assert speicher.lese_wartung_reparaturen(beginn, bis) == [wartung_aktualisiert]


@pytest.mark.parametrize(
    ("art", "ereignis", "anderes_ereignis"),
    [
        (
            "stoerung",
            Stoerung("gleiche-id", datetime(2026, 10, 1, tzinfo=UTC), fehlercode="E1"),
            Stoerung("gleiche-id", datetime(2026, 10, 2, tzinfo=UTC), fehlercode="E2"),
        ),
        (
            "wartung",
            WartungReparatur("gleiche-id", datetime(2026, 10, 1, tzinfo=UTC), "alt"),
            WartungReparatur("gleiche-id", datetime(2026, 10, 2, tzinfo=UTC), "neu"),
        ),
    ],
)
def test_ereignis_id_kann_nicht_auf_andere_anlage_verschoben_werden(
    tmp_path, art, ereignis, anderes_ereignis
):
    """Ein anlagenfremder Upsert wird abgewiesen und lässt den Ursprungseintrag bestehen."""
    speicher_methoden = {
        "stoerung": ("speichere_stoerung", "lese_stoerungen"),
        "wartung": ("speichere_wartung", "lese_wartung_reparaturen"),
    }
    speicher_methode, lese_methode = speicher_methoden[art]
    with SQLiteSpeicher(tmp_path / "ereignisse-anlagen.sqlite", "anlage-a") as anlage_a:
        getattr(anlage_a, speicher_methode)(ereignis)

    with SQLiteSpeicher(tmp_path / "ereignisse-anlagen.sqlite", "anlage-b") as anlage_b:
        with pytest.raises(ValueError, match="gehört bereits zu einer anderen Anlage"):
            getattr(anlage_b, speicher_methode)(anderes_ereignis)
        assert getattr(anlage_b, lese_methode)(
            datetime(2026, 10, 1, tzinfo=UTC), datetime(2026, 10, 3, tzinfo=UTC)
        ) == []

    with SQLiteSpeicher(tmp_path / "ereignisse-anlagen.sqlite", "anlage-a") as anlage_a:
        gelesen = getattr(anlage_a, lese_methode)(
            datetime(2026, 10, 1, tzinfo=UTC), datetime(2026, 10, 3, tzinfo=UTC)
        )
        assert gelesen == [ereignis]
