# PV-Überschussregelung für Home Assistant

Diese Custom Integration übernimmt die Regelung aus `ueberschussregelung_ha.yaml`. Sie liest bestehende Leistungssensoren in Home Assistant, berechnet daraus die Sollwerte und spricht die M-TEC-Wärmepumpe per Modbus TCP und die my-PV ELWA per HTTPS an. Sie lässt sich neben der M-TEC-Integration betreiben.

## Installation

Voraussetzung ist **Home Assistant 2025.12.0 oder neuer**.

- Für die **manuelle Installation** kopierst du `custom_components/pv_surplus_control` aus dem Archiv in den Ordner `custom_components` deiner Home-Assistant-Konfiguration und startest Home Assistant neu.
- Für **HACS** fügst du dieses GitHub-Repository unter **Benutzerdefinierte Repositories** als **Integration** hinzu. Für ein privates Repository benötigt HACS einen GitHub-Token mit Zugriff auf das Repository. [HACS-Anleitung für private Repositories](https://www.hacs.xyz/docs/faq/private_repositories/)
- Ab Home Assistant 2026.11 verwendet der **Marketplace** öffentliche GitHub-Repositories. Füge die Repository-URL unter **Einstellungen → Marketplace → Per Link hinzufügen** hinzu, sobald das Repository öffentlich ist. [Marketplace-Anleitung](https://www.home-assistant.io/integrations/marketplace/#custom-repositories)

## Einrichtung und Umstieg

1. Öffne **Einstellungen → Geräte & Dienste → Integration hinzufügen → PV-Überschussregelung**.
2. Wähle den E3/DC-Netzleistungssensor aus der YAML. Die Regelung erwartet **positiven Netzbezug** und **negative Einspeisung**. Wähle für **OHNE_BATTERIE** zusätzlich die PV-Erzeugungssensoren und den Hausverbrauch aus. Die Sensoren können W oder kW liefern.
3. Trage den Host der Wärmepumpe und die HTTPS-Adresse der ELWA aus deiner YAML ein. Der Modbus-TCP-Port ist standardmässig **502**. Wenn die ELWA ein selbstsigniertes Zertifikat verwendet, kannst du die Zertifikatsprüfung in der Einrichtung abschalten. Die bereitgestellte YAML hatte diese Prüfung deaktiviert.
4. Vergleiche die berechneten Werte mit deiner bisherigen Regelung. Bei der ersten Einrichtung sind **Modbus-Ausgabe** und **HTTPS-Ausgabe** ausgeschaltet. Deaktiviere die bisherige Automation **Überschussregelung – WP und ELWA** und etwaige andere Sender für diese Ausgänge, bevor du die neuen Schalter einschaltest.
5. Wähle in Dashboards und Automationen die neuen Entitäten aus. Die native Modusauswahl stellt **EINSPEISUNG** als Startwert bereit. Modus und beide Freigaben werden nach einer Änderung in der Integration gespeichert.

## Regelung und Anzeigen

| Ausgang | Verhalten |
| --- | --- |
| Wärmepumpe · EINSPEISUNG | Negativen Netzwert umkehren und auf mindestens 0 W begrenzen. |
| Wärmepumpe · OHNE_BATTERIE | PV-Erzeugung summieren und Hausverbrauch abziehen. Der Sollwert beträgt mindestens 0 W. |
| Wärmepumpe · AUS | Bei eingeschalteter Modbus-Ausgabe alle 5 s 0 W senden. Die ELWA arbeitet unabhängig. |
| ELWA | Den Netzwert umkehren und als vorzeichenbehafteten `pid_power` in Watt senden. |

- Beide Ausgänge rechnen im **5-Sekunden-Takt**. Modbus schreibt ein einzelnes Holding-Register **1000** an Geräte-ID **1**. Der Registersensor liest den tatsächlich gemeldeten Wert etwa alle **30 Sekunden** aus, auch bei ausgeschalteter Modbus-Ausgabe.
- Die Wärmepumpe erhält **0 W** bei fehlenden, ungültigen, wiederhergestellten oder seit über **15 Sekunden** ungemeldeten Messwerten. Sollwerte über **65 535 W** ergeben ebenfalls 0 W.
- Die ELWA pausiert bei einem fehlenden, ungültigen oder wiederhergestellten Netzsignal. Wie in der YAML gilt die 15-Sekunden-Grenze nur für die Wärmepumpe. Der HTTP-Status zeigt den letzten Sendeversuch und den Zeitpunkt der letzten bestätigten HTTP-Antwort.
- Die beiden Ausgabeschalter unterbrechen ab dem nächsten Zyklus die Befehle für das jeweilige Gerät. Der WP-Modus **AUS** sendet bei freigegebener Modbus-Ausgabe aktiv 0 W.

## Tests

Einrichtung und Regelung wurden in Home Assistant 2025.12.0, 2025.12.4 und 2026.11.3 geprüft. Simulierte Gegenstellen bestätigten Modbus-Lesen und -Schreiben sowie den HTTPS-Aufruf. Ein Test an den beiden Geräten steht aus.

```sh
python -m pip install -r tests/requirements.txt
python -m pytest -o asyncio_mode=auto tests
```
