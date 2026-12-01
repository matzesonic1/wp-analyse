# Architektur

```
 Wärmepumpe / Sensoren
        │  (Home Assistant · Hersteller-API · Modbus · CSV)
        ▼
 adapters/      → liest Rohdaten, wandelt in Messwert um
        ▼
 speicher/      → SQLite (später optional InfluxDB)
        ▼
 analyse/       → Kennzahlen + Anomalie-Regeln  (reine Funktionen)
        ▼
 alarm/         → entscheidet & versendet Meldungen (Telegram, E-Mail, ntfy)
 dashboard.py   → Streamlit-Dashboard für Messwertverläufe und Kennzahlen
```

## Module
| Modul | Zuständiger Agent | Status |
|---|---|---|
| `models.py` | architekt | vorhanden |
| `config.py` | architekt | vorhanden |
| `simulation.py` | tester | Grundversion |
| `adapters/base.py`, `adapters/csv_adapter.py` | datensammler | generischer CSV-Adapter vorhanden; fokussiertes Luxtronik-CSV-Mapping offen |
| `adapters/luxtronik.py` | datensammler | vorhanden (nur lesend, Live) |
| `adapters/novelan_ladv9.py` | datensammler | vorhanden (Home-Assistant-REST-API) |
| `monitor.py` | datensammler | vorhanden (60-s-Abfrage nach SQLite) |
| `ha_monitor.py` | datensammler | vorhanden (Home-Assistant-Adapter und SQLite) |
| `run.py` | architekt | vorhanden (Sammeln, Regelprüfung und Tagesbericht im Scheduler) |
| `testseite.py` | datensammler | vorhanden (manuelle Testabfrage) |
| `wp-analyse/` | datensammler | Supervisor-App-Konfiguration und Dockerfile vorhanden; Installation, Image-Build und Laufzeit nicht verifiziert |
| `analyse/taktung.py` | analyst | Beispiel vorhanden |
| `analyse/verdichter.py` | analyst | vorhanden (Richtwerte, Herstellerwerte offen) |
| `analyse/spreizung.py`, `effizienz.py`, `komfort.py` | analyst | vorhanden; Grenzen und Tests siehe `backlog.md` |
| `speicher/sqlite.py` | datensammler | relationales Zielschema und Migration im Code; vorhandene Live-DB noch im Altschema |
| `erfassung.py`, `monitoring.py`, `tageslauf.py` | datensammler / alarm / analyst | Orchestrierungsfunktionen vorhanden; `run.py` verbindet die drei Abläufe |
| `alarm/` | alarm | AlarmManager und ntfy vorhanden; Telegram und Laufzeitverdrahtung fehlen |
| `bericht/tagesbericht.py` | analyst | vorhanden |
| `dashboard.py` | Streamlit-Dashboard | vorhanden (Live und Simulation) |

Die Statusangaben beziehen sich auf Code im Repository und die unten aufgeführte
Live-Verifikation, nicht auf einen validierten Dauerbetrieb. Tests mit Fakes belegen
keine reale Verbindung zum Regler oder zu Home Assistant.

## Konzept: Raumtemperaturen und Heizungssteuerung einbinden

### Empfohlener Datenweg

Die Raumtemperatur-Sensoren und der Heizungsregler werden nicht direkt aus der
eWeLink-/Sonoff-Cloud abgefragt. Sonoff-Geräte und der Kellerregler werden zunächst
lokal als Home-Assistant-Entitäten eingebunden. WP-Analyse übernimmt dann ausschließlich
Home-Assistant-Zustände über die bestehende REST-API.

Dieser Weg passt zum vorhandenen `NovelanLadv9Adapter`: Die Herstellerlogik der
Wärmepumpe und die Home-Assistant-Feldzuordnung bleiben voneinander getrennt. Für
Raum- und Reglerdaten wird ein zusätzlicher Home-Assistant-Adapter beziehungsweise
eine gemeinsame HA-Zustandsbasis benötigt. Beide Implementierungen müssen
`DatenAdapter` verwenden und müssen keine Steuerbefehle senden.

### Datenvertrag

Jede Quelle liefert einen UTC-Index und die Projektfeldnamen. Die ersten Räume sind:

| Logischer Raum | Projektfeld | Zusätzliche Metadaten |
|---|---|---|
| Küche | `raum_kueche_c` | Fläche in m², Solltemperatur |
| Hobbyraum | `raum_hobbyraum_c` | Fläche in m², Solltemperatur |
| Schlafzimmer | `raum_schlafzimmer_c` | Fläche in m², Solltemperatur |

Der Keller wird nicht als normaler Wohnraum gewertet, sondern mit klar benannten
Feldern für den Reglerzustand modelliert, zum Beispiel Soll-/Isttemperatur,
Betriebsprogramm, Ventil-/Stellungsstatus und Datenverfügbarkeit. Die genaue Benennung
ist erst nach der Live-Inventur der Home-Assistant-Entitäten festzulegen. Steuerbare
Entitäten dürfen zunächst nur lesend verwendet werden.

Die Raumtemperatur wird weiterhin in `raum_messwert` gespeichert. Ergänzende Raum-
und Gebäudemetadaten werden nicht als dynamische Messwertspalten gespeichert:

- `raum_name`
- `raum_flaeche_m2`
- `raum_soll_c`
- optional `heizzone`
- optional `home_assistant_entity_id` in der lokalen Konfiguration

`raum_soll_c` kann über Zeiträume variieren und gehört deshalb in den
Zuordnungs-/Sollwertkontext der Messreihe. `raum_flaeche_m2` ist stabile Raum-
metadateninformation und darf nicht bei jeder Messung dupliziert werden.

### Zeit- und Datenqualität

WP-Daten, Raumdaten und Reglerdaten können unterschiedliche Abtastraten haben.
Daher wird keine Gleichzeitigkeit durch identische Zeitstempel erzwungen:

1. Jede Quelle speichert nur gemeldete Werte mit ihrem UTC-Zeitstempel.
2. Für gemeinsame Auswertungen wird ein konfigurierbares Zeitraster, zunächst
   15 Minuten, verwendet.
3. Fehlende Werte werden nicht auf 0 gesetzt und kein unbekannter Zustand wird als
   „aus“ interpretiert.
4. Nur innerhalb einer konfigurierten Maximaldauer wird der letzte bekannte Wert
   zeitlich fortgeschrieben. Sensorlücken bleiben als Datenqualitätsbefund sichtbar.
5. Raumtemperatur, Sollwert und WP-Betriebszustand erhalten gemeinsam nur dann eine
   gemeinsame Kennzahl, wenn beide Seiten für das jeweilige Intervall ausreichend
   abgedeckt sind.

Die bestehende Grenze `max_datenluecke_min` wird für die Abtastregel verwendet,
muss aber gegebenenfalls je Datenquelle ergänzt werden. Schwellwerte bleiben in
`config.py`.

### Analyse in Stufen

Die erste Stufe bildet nur belastbare Einzelkennzahlen:

- Raumwärme und Komfort je Raum: Mitteltemperatur, Zeit unter Soll, Dauer einzelner
  Untertemperaturphasen und kritische Mindesttemperatur.
- Kellerregler: Soll-Ist-Abweichung, Betriebsprogramm und verifizierte Datenabdeckung.
- WP: elektrische Leistung, Verdichterzustand, Laufzeiten und Außentemperatur.
- Gebäude-/Raumvergleich: Gewichtete Durchschnittstemperatur und
  `leistung_w / raum_flaeche_m2` beziehungsweise `energie_kwh / raum_flaeche_m2`
  nur bei bestätigten Energiegrenzen.

Die zweite Stufe verknüpft die Zeitreihen:

- Welche Räume bleiben bei gleicher Außentemperatur kälter?
- Wie verändert sich die WP-Leistung bei Raumisttemperatur und Soll-Ist-Abweichung?
- Entspricht die nachgefragte Heizleistung dem Verlauf der Raumtemperaturen?
- Welche Räume oder Zonen benötigen einen Abgleich, wenn sie bei vergleichbarer
  Solltemperatur deutlich weniger Wärme aufnehmen?

Die erste Auswertung darf keine kausale Aussage „Wärmepumpe zu klein“ oder
„Raum braucht hydraulischen Abgleich“ aus einzelnen Messwerten ableiten. Solche
Hinweise benötigen mindestens Außentemperatur, einen längeren Zeitraum und eine
definierte Datenabdeckung.

### Erste Umsetzungsschritte

1. **Bestandsaufnahme:** Entity-IDs, Einheiten, Zeitstempel, Verfügbarkeit,
   Soll-/Istwerte und der tatsächliche Modus des Kellerreglers in Home Assistant
   inventarisieren. Das ist eine Live-Prüfung, kein automatisierter Produktivtest.
2. **Gemeinsames HA-Mapping:** Raum- und Reglerentitäten über Konfiguration auf
   Projektfelder abbilden. Kein Secret oder keine feste LAN-Adresse in den Code.
3. **Raummetadaten:** Küche, Hobbyraum und Schlafzimmer mit Fläche und Sollwert
   konfigurieren; Keller als separate Regler-/Zonendaten führen.
4. **Datenqualität:** UTC-Normalisierung, Quellabdeckung, Lücken und
   unbekannte/veraltete Zustände vor der Verknüpfung prüfen.
5. **Verknüpfte Kennzahlen:** Nur reine DataFrame-Funktionen für Raumkomfort,
   gewichtete Raumkennzahlen und WP-Raum-Beziehungen ergänzen.
6. **Dashboard:** getrennte Darstellungen für WP-Zeitreihe, Raumtemperaturen,
   Sollwerte, Kellerregler und flächenbezogene Kennzahlen bereitstellen.
7. **Validierung:** synthetische Räume und Zeitraster, mehrere Flächen, fehlende
   Werte, unbekannte Sensorzustände und große Datenlücken testen.

## Streamlit-Dashboard

Das Dashboard (`src/wpanalyse/dashboard.py`) zeigt im Hauptbereich zuerst die aktuellen
Messwerte und die Verdichterbewertung, danach Temperatur-, Leistungs-, Start- und
Laufzeitverläufe, Betriebsart und – sofern die Daten reichen – den AZ-Vergleich. Eine
freie Messwertauswahl mit Kennzahlen und optional getrennten Diagrammen sowie eine
aufklappbare Tabelle aller Messwerte schließen den Bereich ab. Abschnitte, für die
keine passenden Messwerte vorliegen, zeigen einen erklärenden Hinweis oder entfallen.

Die Sidebar wählt die Datenquelle (Live-Betrieb oder Simulation). Im Live-Betrieb
enthält sie außerdem Luxtronik-Host und -Port sowie den dargestellten Zeitraum
(1–72 Stunden, Standard 6 Stunden); das konfigurierte Abfrageintervall wird im
Hauptbereich angezeigt. Live-Abfragen erfolgen nur lesend; die Intervallprüfung und
ihre Grenzen bei gleichzeitigen Prozessen sind unten beschrieben. In der Simulation zeigt das Hauptfeld den Hinweis
„Simulierte Messdaten“ und verwendet simulierte Daten statt Regler und SQLite.

Die vorhandene Logging-Steuerung liegt ebenfalls in der Sidebar und ist von der
Datenquellenauswahl getrennt:

- „Anwendungslogs“ ist ein Ein/Aus-Schalter, kein Logstufenwert. Standardmäßig ist
  er eingeschaltet. Daneben wählt eine Logstufen-Auswahl `DEBUG`, `INFO`, `WARNING`
  oder `ERROR`; sie bezeichnet die Mindeststufe, die ausgegeben wird. Die Auswahl ist
  nur aktiv, wenn Anwendungslogs eingeschaltet sind.
- „Aus“ unterdrückt `DEBUG`, `INFO` und `WARNING`; `ERROR`-Meldungen bleiben immer
  erhalten. Mit eingeschaltetem Logging gilt die gewählte Mindeststufe, wobei
  `ERROR` ebenfalls nie unterdrückt wird. Das verhindert, dass ein Diagnose-Schalter
  Fehler unsichtbar macht.
- Die GUI-Einstellung wirkt auf den gesamten Dashboard-Prozess und damit auf alle
  Browser-Sitzungen dieses Prozesses, nicht nur auf den Browser, der sie geändert hat.
  Sie gilt bis zur nächsten Änderung oder zum Neustart des Prozesses und wird nicht
  dauerhaft gespeichert. Bei der ersten Dashboard-Ausführung im Prozess initialisiert
  `WPANALYSE_LOG_LEVEL` die Stufe (Standard `INFO`, ungültiger Wert: `INFO`); eine
  Änderung in der GUI hat bis zum Neustart Vorrang. Andere Sitzungen übernehmen
  den Prozesszustand bei ihrem nächsten vollständigen Dashboard-Rerun.
- Betroffen sind die Anwendungs-Logmeldungen des Dashboard-Prozesses, einschließlich
  der von ihm aufgerufenen WP-Analyse-Module. Sie erscheinen auf `stdout` und damit
  je nach Startart im Terminal beziehungsweise in den Supervisor-App-Logs. Sie werden
  nicht als Logansicht im Dashboard-Hauptbereich dargestellt. Streamlit-eigene
  Server-/Zugriffsprotokolle und die sichtbare Fehleranzeige der Oberfläche sind
  davon unabhängig.

## Test- und CI-Konzept

### Testebenen
- **Unit-Tests:** reine Analysefunktionen und Datenverarbeitung mit kleinen, synthetischen
  DataFrames. Grenzwerte, fehlende Werte und nicht auswertbare Kennzahlen werden explizit geprüft.
- **Adapter- und Simulationstests:** synthetische oder gemockte Antworten prüfen Feldmapping,
  UTC-Zeitstempel und Fehlerbehandlung. Sie belegen keinen Zugriff auf reale Geräte.
- **Integrations-Tests:** Speicher- und Ablaufpfade verwenden temporäre SQLite-Datenbanken sowie
  Fake-Adapter, Fake-Melder und kontrollierte Eingaben; kein echter Netzwerkzugriff.
- **Manuelle Live-Prüfungen:** Regler, Home Assistant und App-Laufzeit bleiben separat zu
  verifizieren und sind kein Bestandteil der CI.

Neue Funktionen erhalten Tests mit synthetischen Daten; externe Systeme und Zugangsdaten sind
für die Tests nicht erforderlich. Die Tests sollen reproduzierbar, zeitunabhängig und ohne
Wartezeiten laufen. Der lokale Qualitätslauf besteht aus `ruff check .` und `pytest`.

### CI-/Build-Abgrenzung

Der Workflow [`quality-checks.yaml`](../.github/workflows/quality-checks.yaml) führt bei
jedem Pull Request und bei Pushes auf `main` den Job „Python quality checks“ mit Python 3.11
aus. Er installiert das Projekt samt Entwicklungsabhängigkeiten mit
`python -m pip install -e ".[dev]"` und führt `ruff check .` sowie `pytest` aus. Die lokalen
Prüfungen entsprechen den CI-Kommandos; nach der Installation sind sie mit `ruff check .`
und `pytest` ausführbar.

Der Workflow [`quality-checks.yaml`](../.github/workflows/quality-checks.yaml) ist auch als
wiederverwendbarer Workflow verfügbar. [`build-app.yaml`](../.github/workflows/build-app.yaml)
ruft ihn als abhängigen Job auf; Image-Build und Multi-Arch-Manifest warten auf erfolgreiche
Ruff- und pytest-Prüfungen. Das gilt für Pushes auf `main` und manuelle Build-Aufrufe; bei
Pull Requests bleibt der Image-Build ein nicht veröffentlichender Testlauf.

Die Workflows benötigen für Qualitätschecks und Image-Build keine Wärmepumpen- oder
Home-Assistant-Zugangsdaten. Tests mit Fakes und synthetischen Daten belegen keine reale
Geräteverbindung; Installation und Betrieb der App auf Home Assistant müssen weiterhin
separat geprüft werden.

Damit die Qualitätschecks ein Merge-Gate sind, muss die Repository-Administration den
Statuscheck des Jobs in den Branch-Protection- beziehungsweise Ruleset-Einstellungen für
`main` als erforderlich aktivieren. Der Image-Publish ist durch die Workflow-Abhängigkeit ebenfalls
an erfolgreiche Tests und Lint-Prüfungen gebunden; der Statuscheck vor Merge bleibt eine
separate Repository-Einstellung.

## Protokollierung

### Implementierter Stand

Für das Dashboard verwaltet `wpanalyse.logging_config` die Einstellungen unter
einer Sperre. Die Konfiguration verwendet den Logger-Namensraum `wpanalyse` mit
einem wiederverwendeten `stdout`-Handler und ohne Propagation zum Root-Logger. Die
anfängliche Stufe stammt aus
`WPANALYSE_LOG_LEVEL` (Standard `INFO`; im Dashboard wird ein ungültiger Wert auf
`INFO` zurückgesetzt). Die Sidebar kann Anwendungslogs ein- und ausschalten sowie
`DEBUG`, `INFO`, `WARNING` oder `ERROR` wählen. „Aus“ setzt die Mindeststufe auf
`ERROR`. Das sind prozessweite Einstellungen, keine dauerhafte Speicherung.
`monitor.main()` ruft dieselbe Konfigurationsfunktion ohne Logger-Namensraum auf;
damit konfiguriert dieser CLI-Einstieg den Root-Logger. Der Helfer verwendet
standardmäßig `WPANALYSE_LOG_LEVEL` oder `INFO`.

Für `DEBUG` wird ein eigenes Format verwendet: Neben Zeit und Stufe enthält es
`pid` als numerische Prozess-ID sowie `quelle` aus Loggername und aufrufendem
Funktionsnamen. Die Diagnose-Helfer setzen `stacklevel`, damit `quelle` den
aufrufenden Diagnoseort statt des Hilfsfunktionsnamens bezeichnet. Das Format für
`INFO`, `WARNING` und `ERROR` bleibt unverändert. Diagnosewerte wie Intervall,
Alter, Grenzwert, Zeitraum, Zeilenanzahl, Dauer sowie Ergebnis und Kategorie sind
numerische Werte oder feste Bezeichner. Hosts, IP-Adressen, Ports, Dateipfade,
Secrets und Messwerte gehören nicht zu den ausgegebenen Diagnosefeldern.

`dashboard.main()` ruft `initialisiere_dashboard_logging()` auf. Diese Funktion
initialisiert die Dashboard-Einstellungen und versucht bei ihrem ersten Aufruf im
Prozess einmalig `Dashboard initialisiert` auf `INFO` auszugeben; die Meldung kann
durch die aktuelle Logstufe unterdrückt werden und wird später nicht nachgeholt.
Sie bezeichnet diesen Aufruf, nicht den Start eines Servers oder Betriebssystems-
Prozesses.

`Monitor.einmal()` protokolliert Abfragebeginn und -ende auf `DEBUG`; die Dauer wird
mit `time.monotonic()` in Millisekunden gemessen. Das Endergebnis ist `erfolg`,
`leer` oder `fehler`. Adapterfehler werden ohne Exception-Text einer festen Kategorie
zugeordnet (`timeout`, `verbindung`, `datenformat` oder `unbekannt`) und als
`ERROR`-Diagnose protokolliert. Leere Messungen ergeben eine `WARNING`-Diagnose.
Beim Speichern protokolliert der Monitor auf `DEBUG` Erfolg mit Zeilenzahl und Dauer
oder einen Fehler; Speicherfehler werden als `datenbank`-Zustand gemeldet. Eine
erfolgreiche Speicherung behält die bestehende `INFO`-Meldung mit Messzeitpunkt.

Im Dashboard protokolliert `frage_regler_ab` die Intervallentscheidung: Bei einer
jüngsten gespeicherten Messung mit Alter kleiner als `intervall_s - 5` Sekunden
wird übersprungen; sonst wird `Monitor.einmal()` aufgerufen. Ist keine Messung
da, wird die Entscheidung `keine_messung` protokolliert. Die Prüfung ist keine
atomare Sperre zwischen Prozessen. Öffnen und Lesen der SQLite-Datenbank werden
mit Vorgang, Ergebnis und Dauer auf `DEBUG` protokolliert; beim Lesen kommt bei
Erfolg die Zeilenzahl hinzu. Öffnungs- und Lesefehler erzeugen eine gedrosselte
`ERROR`-Diagnose und werden weitergeworfen.

`diagnose_gedrosselt` serialisiert ihren Statuszugriff mit einer Sperre. Für ein
Ereignis werden Zustandswechsel sofort protokolliert; Wiederholungen desselben
Zustands werden bis zur 60-Sekunden-Grenze gezählt und dann zusammengefasst.
`diagnose_wiederhergestellt` beendet den gespeicherten Zustand und protokolliert
eine Wiederherstellung. Es gibt keine Garantie für Abfrageausschluss oder einen
bestimmten Streamlit-Rerun-/Fragment-Lebenszyklus.

Der Filter in `logging_config.py` entfernt Werte aus Umgebungsvariablen, deren Namen
auf bekannte Geheimnisbegriffe passen, und unterdrückt Exception- und Stack-Details.
Das ist keine vollständige Datenschutz- oder Redaktionsgarantie: Die Tests prüfen
nur ausgewählte künstliche Geheimnisse, IP-/Host-Texte und Tracebacks in konkreten
Diagnosepfaden. Insbesondere belegt das keine Filterung beliebiger Fremdlogs,
Messwerte oder unbekannter Geheimnisse.

### Abdeckung in `tests/test_debug_diagnose.py`

Die Tests verwenden Fake-Adapter und -Speicher, synthetische DataFrames und
`caplog`; sie führen keinen realen Regler- oder SQLite-Zugriff aus. Abgedeckt sind:

- Erfolgreiche Monitor-Abfrage mit `DEBUG`-Beginn/-Ende und erfolgreichem
  Speichervorgang, bestehende `INFO`-Erfolgsmeldung sowie das Fehlen dieser
  Debug-Ereignisse bei `INFO`.
- Adapterfehler der vier Kategorien mit Prüfungen auf Exception-Text, Test-IP und
  Traceback; außerdem leere Messung und Speicherfehler.
- Drosselung, Zusammenfassung, Zustandswechsel und Wiederherstellung mit einer
  kontrollierten monotonen Uhr.
- Dreimalige Dashboard-Intervallprüfung mit Überspringen und ohne Protokollierung
  des übergebenen Test-Hosts; Fehler beim Lesen mit Diagnose und erneutem Werfen.
- Zehn parallele Aufrufe der Initialisierungsfunktion: einmalige Meldung und genau
  ein markierter Dashboard-Handler.

Die gezielte Validierung umfasste 48 Tests; Tests und Ruff bestanden.
Diese Tests belegen nicht den vollständigen Streamlit-Lebenszyklus, echte
Dashboard-Reruns/Fragmente oder getrennte Prozesse. Offen sind insbesondere Tests
für den tatsächlichen Dashboard-Start, alle GUI-Stufen und deren Prozesswirkung,
Abfragepfade mit keiner/veralteter Messung, DB-Öffnungsfehler und erfolgreiche
Datenbanklesevorgänge. Auch die Dauerwerte werden nicht mit einer Fake-Uhr
abgenommen; die Drosselung verwendet zwar eine kontrollierte Uhr, aber keine
vollständige Prüfung aller Zusammenfassungsfälle ist damit verbunden. Die
Datenschutzprüfungen sind fallbezogen und keine umfassende Allowlist- oder
Geheimnisfreiheit-Abnahme.

### Bedienung

Das Dashboard kann mit `python -m streamlit run src\wpanalyse\dashboard.py`
gestartet werden. Anwendungslogs erscheinen im `stdout` des Dashboard-Prozesses;
`DEBUG` schaltet die beschriebenen Diagnoseereignisse frei. Die Sidebar-Einstellung
wirkt prozessweit. Die Intervallprüfung kann eine Reglerabfrage überspringen, wenn
die letzte gespeicherte Messung noch innerhalb der Grenze liegt.

## Live-Datenfluss
```
 Luxtronik-Regler ──(TCP 8889, lesend)──► LuxtronikAdapter.aktuell()
        ▼
 Monitor (≥ 60 s) ──► SQLiteSpeicher (data/wp.sqlite) ──► dashboard.py / analyse/
```
Der Regler hat keine Historie; Daten entstehen nur, solange Monitor oder Dashboard laufen.
Das Dashboard verwendet die oben beschriebene Intervallprüfung anhand der letzten
Messung; sie garantiert bei parallelen Prozessen keine gegenseitige Ausschließung.
Siehe [`luxtronik-anbindung.md`](luxtronik-anbindung.md).

## Integrierter Dauerbetrieb

`python -m wpanalyse.run` verbindet `sammle_und_speichere`, `pruefe_und_melde` und
`erzeuge_tagesbericht`. Der Lauf nutzt den `NovelanLadv9Adapter` und benötigt daher
`HA_URL`, `HA_TOKEN` und mindestens eine konfigurierte `NOVELAN_ENTITY_*`-Variable.
Das Sammelintervall wird in Sekunden über `--intervall` oder `WPANALYSE_INTERVAL`
gesetzt (Standard: 60); Datenbank und Berichtsziel sind über `--db` /
`WPANALYSE_DB` und `--bericht-ordner` / `WPANALYSE_REPORT_DIR` konfigurierbar.
Die Regeln werden beim Start und anschließend alle 15 Minuten über die letzten
31 Tage geprüft. An jedem UTC-Tageswechsel wird der Bericht des abgeschlossenen
Vortags unter `<Berichtsziel>/JJJJ-MM-TT.md` gespeichert.

Mit `NTFY_TOPIC` werden Alarme über ntfy versendet; ohne ntfy-Konfiguration werden
Befunde protokolliert. Sammel-, Prüf- oder Berichtsfehler beenden den Prozess mit
Fehlerstatus, statt den fehlgeschlagenen Lauf als erfolgreich zu behandeln. Strg+C
und SIGTERM beenden den Scheduler geordnet. Die Regelprüfung und Berichtserzeugung
arbeiten mit den gespeicherten Werten; die Tagesberichte verwenden UTC.

Die am 07.11.2026 geprüfte `data/wp.sqlite` enthielt 58 Messungen, bestand die
SQLite-Integritätsprüfung und wies 5 Abstände von mehr als 90 Sekunden auf. Sie enthält
noch das Altschema `messwerte(zeit_ns, daten)` statt des relationalen Zielschemas.
**Vor dem ersten Öffnen dieser Datei mit dem aktuellen `SQLiteSpeicher` sichern**: Die
Schema-Migration wird beim Initialisieren automatisch ausgeführt.
Der Live-Reglerzugriff über das Streamlit-Dashboard wurde am selben Tag erfolgreich
geprüft; Dauerbetrieb ist nicht validiert.

## Home-Assistant-App

```
Wärmepumpe → Home-Assistant-Integration → HA-Entitäten / REST-API
          → NovelanLadv9Adapter → ha_monitor.py → SQLiteSpeicher (/data/wp.sqlite)
```

`python -m wpanalyse.ha_monitor` startet den eigenständigen Monitor. Das Repository
enthält die Supervisor-App unter `wp-analyse/`, deren Einstieg `ha_monitor.py` mit
Supervisor-Optionen startet. Der lokale amd64-Container-Build war laut
[`home-assistant-betrieb.md`](home-assistant-betrieb.md) erfolgreich; Installation und
tatsächlicher Start auf Home Assistant OS wurden nicht verifiziert. Die App-Konfiguration
legt `/data/wp.sqlite` als Datenbankpfad fest; ob dieses Verzeichnis im Zielsystem
dauerhaft gesichert wird, hängt von der jeweiligen Installation ab. Der App-Build ist
für `aarch64` und `amd64` konfiguriert; der aarch64-Build wurde nicht nachgewiesen.
`armv7`/32-Bit ist nicht freigegeben. Ein nativer Home-Assistant-Integration- oder
Dashboard-Export ist nicht enthalten.

## Datenformat
Ein pandas-DataFrame mit `DatetimeIndex` (UTC), eine Spalte je Feld aus `docs/fachwissen.md`.
Fehlende Werte = `NaN`. Abtastrate typisch 1 Minute.

## Datenbankschema (Ziel)
Die SQLite-Datenbank speichert Messwerte pro Anlage und Zeitpunkt. Alle Messzeitpunkte werden
als UTC-Nanosekunden (`INTEGER`) gespeichert. Pflichtfelder sind nur `anlage.anlage_id`,
`messwert.anlage_id` und `messwert.zeit_ns`; nicht verfügbare Messwerte bleiben `NULL`.
SQLite-Fremdschlüsselprüfungen sind für jede Verbindung aktiviert.
Der zusammengesetzte Schlüssel `(anlage_id, zeit_ns)` erlaubt mehrere Anlagen und verhindert
doppelte Messzeilen für denselben Zeitpunkt einer Anlage.

### `anlage`
| Spalte | SQLite-Typ | NULL? | Bedeutung |
|---|---|---:|---|
| `anlage_id` | `TEXT PRIMARY KEY` | nein | Vom Betreiber vergebene, stabile Anlagen-ID |
| `name` | `TEXT` | ja | Anzeigename |
| `hersteller` | `TEXT` | ja | Hersteller, falls bekannt |
| `modell` | `TEXT` | ja | Modell, falls bekannt |

### `messwert`
| Spalte | SQLite-Typ | NULL? | Bedeutung |
|---|---|---:|---|
| `anlage_id` | `TEXT` | nein | Fremdschlüssel auf `anlage.anlage_id` |
| `zeit_ns` | `INTEGER` | nein | Messzeitpunkt als UTC-Nanosekunden seit Epoche |
| `aussen_c` | `REAL` | ja | Außentemperatur in °C |
| `vorlauf_c` | `REAL` | ja | Vorlauftemperatur in °C |
| `ruecklauf_c` | `REAL` | ja | Rücklauftemperatur in °C |
| `verdichter_an` | `INTEGER` | ja | Verdichterzustand (`0`/`1`) |
| `verdichter_hz` | `REAL` | ja | Verdichterfrequenz in Hz |
| `betriebsart` | `TEXT` | ja | Zum Beispiel `heizen`, `warmwasser`, `abtauen`, `aus` |
| `heizstab_an` | `INTEGER` | ja | Heizstabzustand (`0`/`1`) |
| `leistung_w` | `REAL` | ja | Elektrische Momentanleistung in W |
| `strom_kwh` | `REAL` | ja | Elektrische Energie des Messintervalls in kWh |
| `strom_zaehler_kwh` | `REAL` | ja | Bestätigter kumulativer Strom-Energiezählerstand in kWh |
| `waerme_w` | `REAL` | ja | Erzeugte Wärmeleistung in W |
| `waerme_kwh` | `REAL` | ja | Erzeugte Wärmeenergie des Messintervalls in kWh |
| `waerme_zaehler_kwh` | `REAL` | ja | Bestätigter kumulativer Wärme-Energiezählerstand in kWh |
| `verdichter_starts_zaehler` | `INTEGER` | ja | Kumulativer Startzählerstand, nicht Starts je Messzeile |
| `verdichter_betriebszeit_zaehler_s` | `REAL` | ja | Bestätigter kumulativer Betriebszeit-Zählerstand in Sekunden |
| `verdichter_laufzeit_intervall_s` | `REAL` | ja | Verdichterlaufzeit im Messintervall in Sekunden |
| `warmwasser_c` | `REAL` | ja | Warmwassertemperatur in °C |
| `ruecklauf_soll_c` | `REAL` | ja | Rücklauf-Solltemperatur in °C |
| `quelle` | `TEXT` | ja | Adapter oder Herkunft, zum Beispiel `luxtronik` oder `csv` |
| `rohfelder_json` | `TEXT` | ja | JSON-Objekt mit unverändert übernommenen, noch nicht zugeordneten Quellfeldern |

Primärschlüssel: `(anlage_id, zeit_ns)`; `anlage_id` ist Fremdschlüssel auf `anlage.anlage_id`.
`strom_kwh` und `waerme_kwh` bezeichnen ausschließlich Energie im Messintervall. Zählerstände
werden separat gespeichert und dürfen erst befüllt werden, wenn Einheit, Zählerverhalten und
Bilanzgrenze der Datenquelle bestätigt sind. Rohdatenfelder ohne bestätigte
Bedeutung gehören nicht in die typisierten Analysefelder; falls sie aufbewahrt werden, bleiben sie
als Schlüssel/Wert-Paare in `rohfelder_json` und sind für Analysen nicht automatisch verfügbar.

### `raum_messwert`
Eine Zeile pro Anlage, Zeitpunkt und Raum; Primärschlüssel `(anlage_id, zeit_ns, raum_name)`.
`anlage_id TEXT NOT NULL` verweist auf `anlage`, `zeit_ns INTEGER NOT NULL` ist UTC-Nanosekunde,
`raum_name TEXT NOT NULL` benennt den Raum, `raum_c REAL NULL` speichert die Temperatur in °C und
`soll_c REAL NULL` den zu diesem Zeitpunkt gültigen Sollwert in °C. Damit bleiben beliebig viele
Räume möglich, ohne Spalten dynamisch anzulegen.

### `stoerung` und `wartung_reparatur`
`stoerung` enthält `ereignis_id TEXT PRIMARY KEY`, `anlage_id TEXT NOT NULL`,
`beginn_ns INTEGER NOT NULL`, `ende_ns INTEGER NULL`, `fehlercode TEXT NULL`,
`beschreibung_roh TEXT NULL` und `quelle TEXT NULL`. Herstellerfehlercodes bleiben zunächst
unverändert; dekodierte Diagnosen benötigen eine separat geprüfte Code-Zuordnung.

`wartung_reparatur` enthält `ereignis_id TEXT PRIMARY KEY`, `anlage_id TEXT NOT NULL`,
`zeit_ns INTEGER NOT NULL`, `komponente TEXT NULL`, `massnahme TEXT NOT NULL`,
`bestaetigter_fehler TEXT NULL` und `quelle TEXT NULL`. Diese dokumentierten Ereignisse sind
später nötig, um Defektvorhersagen mit bestätigten Fällen statt bloßen Auffälligkeiten zu bewerten.

### Importzuordnung und Migration
Die geplante Luxtronik-CSV-Zuordnung umfasst `aussen_c`, `vorlauf_c`, `ruecklauf_c`,
`verdichter_an`, `heizstab_an`, `betriebsart` und `verdichter_starts_zaehler`; die namenlose
erste Spalte ist der Zeitstempel. Der generische `CsvAdapter` setzt derzeit eine benannte
Zeitspalte voraus und implementiert diese Feldzuordnung noch nicht. `waerme_w` bleibt
Wärmeleistung. Im vorliegenden Export gibt es keine bestätigte elektrische Leistung oder
elektrische Energie, daher sind `leistung_w`, `strom_kwh` und `waerme_kwh` aus diesem Export
nicht belegbar und die Arbeitszahl nicht berechenbar. `lux_ID_WEB_WMZ_*`,
Laufzeit-/Abtauungswerte und `ERROR_Nr0–4` werden erst nach Prüfung ihrer Bedeutung und Einheit
zugeordnet.

Der aktuelle `SQLiteSpeicher` verwendet das relationale Zielschema und migriert das frühere
`messwerte(zeit_ns, daten)`-Format beim Öffnen unter der Standard-Anlagen-ID. Diese Migration
ist im Code implementiert und mit synthetischen Testdaten geprüft. Die am 07.11.2026
vorhandene `data/wp.sqlite` liegt jedoch noch im alten Format; sie wurde nicht migriert.
Vor ihrer ersten Öffnung mit dem aktuellen Speicher ist eine Sicherung erforderlich.
