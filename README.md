# PV-Überschussregelung für Home Assistant

![Logo der PV-Überschussregelung mit Solarmodul, Wärmepumpe und Warmwasserspeicher](custom_components/pv_surplus_control/brand/icon.png)

Diese Custom Integration übernimmt die Regelung aus `ueberschussregelung_ha.yaml`. Sie liest Leistungssensoren in Home Assistant, berechnet daraus Sollwerte und steuert M-TEC-Wärmepumpen per Modbus TCP und my-PV ELWAs per HTTPS. Du kannst mehrere Geräte beider Typen einzeln hinzufügen und die Integration neben der M-TEC-Integration betreiben.

## Installation

Voraussetzung ist **Home Assistant 2025.12.0 oder neuer**.

- Für die **manuelle Installation** kopierst du `custom_components/pv_surplus_control` aus dem Archiv in den Ordner `custom_components` deiner Home-Assistant-Konfiguration und startest Home Assistant neu.
- Für **HACS** fügst du die GitHub-Repository-URL unter **Benutzerdefinierte Repositories** als **Integration** hinzu. [HACS-Anleitung](https://www.hacs.xyz/docs/faq/custom_repositories/)
- Ab Home Assistant 2026.11 fügst du die Repository-URL unter **Einstellungen → Marketplace → Per Link hinzufügen** hinzu. [Marketplace-Anleitung](https://www.home-assistant.io/integrations/marketplace/#custom-repositories)

## Einrichtung und Umstieg

1. Öffne **Einstellungen → Geräte & Dienste → Integration hinzufügen → PV-Überschussregelung**. Wähle **M-TEC Wärmepumpe (Modbus TCP)** oder **my-PV ELWA (HTTPS)**. Wiederhole den Schritt für jedes weitere Gerät.
2. Gib dem Gerät einen Namen und wähle seinen Netzleistungssensor. Die Regelung erwartet **positiven Netzbezug** und **negative Einspeisung**. Wähle für den Wärmepumpenmodus **OHNE_BATTERIE** zusätzlich PV-Erzeugung und Hausverbrauch. Die Sensoren können W oder kW liefern.
3. Trage pro Gerät die Verbindungsdaten ein. Für Modbus kannst du Host, Port, Geräte-ID und Holding-Register festlegen. Die Standardwerte sind Port **502**, Geräte-ID **1** und Register **1000**. Für eine ELWA gibst du ihre eigene HTTPS-Adresse ein. Bei einem selbstsignierten ELWA-Zertifikat kannst du die Zertifikatsprüfung für dieses Gerät abschalten.
4. Vergleiche die Sollwerte, bevor du den Ausgabeschalter des Geräts einschaltest. Bei neu hinzugefügten Geräten ist die Ausgabe zunächst aus. Deaktiviere beim Umstieg von der YAML die bisherige Automation **Überschussregelung – WP und ELWA** und etwaige andere Sender für denselben Ausgang, bevor du die neuen Ausgänge freigibst.

Eine vorhandene Einrichtung aus Version 0.1 mit einer Wärmepumpe und einer ELWA behält ihre Entitäten, Messquellen und Ausgabeschalter. Weitere Geräte kannst du direkt hinzufügen. Die Wärmepumpen starten beim erstmaligen Einrichten im Modus **EINSPEISUNG**. Modus und Ausgabefreigabe werden pro Eintrag gespeichert.

### Gerät entfernen

Öffne unter **Einstellungen → Geräte & Dienste → Geräte** das gewünschte Gerät und wähle im Menü **Löschen**. Home Assistant entfernt die Entitäten für dieses Gerät und die Integration beendet dessen Regelung. Bei einem älteren gemeinsamen Eintrag bleiben das jeweils andere Gerät und seine Einstellungen erhalten.

## Geräte priorisieren

Öffne beim jeweiligen Eintrag unter **Einstellungen → Geräte & Dienste → PV-Überschussregelung** die **Optionen**. Gib jedem Gerät, das an der Verteilung teilnehmen soll, eine Priorität ab **1** und eine **Leistungsgrenze in Watt**. Die Geräte müssen denselben Netzsensor verwenden. **Priorität 1** wird zuerst berücksichtigt, **Priorität 2** erhält den verbleibenden Überschuss bis zu ihrer Grenze. Mit **Priorität 0** bleibt das Gerät in der bisherigen Einzelregelung.

Beispiel bei **2 800 W** verfügbarem Überschuss und Geräten im Stillstand

| Gerät | Priorität | Leistungsgrenze | Sollwert |
| --- | ---: | ---: | ---: |
| M-TEC Wärmepumpe | 1 | 2 000 W | 2 000 W |
| my-PV ELWA | 2 | 3 000 W | 800 W |

- Eine freigegebene Wärmepumpe reserviert ihren Bedarf bis zur eingestellten **Leistungsgrenze**. Nachrangige Geräte erhalten erst Leistung, wenn dieser Bedarf gedeckt ist und Netzüberschuss übrig bleibt. Bei fehlenden oder veralteten Wärmepumpen-Messwerten pausieren nachrangige Geräte am selben Netzsensor.
- Mit einem optionalen **Freigabesensor** erhält das Gerät nur bei Zustand **Ein** einen positiven Sollwert. Der Zustand **Aus**, der Wärmepumpenmodus **AUS** oder ein abgeschalteter Modbus-Ausgang geben die Reservierung der Wärmepumpe frei. Ist ihr Freigabesensor vorübergehend nicht verfügbar, bleibt ihr Vorrang bestehen.
- Ist für die Wärmepumpe ein **Istleistungssensor** ausgewählt, reduziert ihr tatsächlicher Stromverbrauch die noch reservierbare Leistung. Im Modus **OHNE_BATTERIE** basiert ihr Sollwert auf PV-Erzeugung abzüglich Hausverbrauch. Die Wärmepumpe kann so auch bei 0 W Netzeinspeisung einen Sollwert erhalten, etwa während der Akku lädt. Der Hausverbrauchssensor soll die Hausverbraucher inklusive ELWA erfassen und die Batterieladeleistung ausklammern.
- Bei der ELWA berücksichtigt die Verteilung die bereits zugeteilte und am Gerät gemessene Leistung. Die ELWA meldet ihre Istleistung über `/data.jsn` und erhält ihren Anteil direkt als Watt-Sollwert. Stelle die Leistungsgrenze entsprechend deinem Gerät ein. [my-PV Steuerungsdokumentation](https://download.my-pv.com/acelwa2/AC_ELWA_2_Documentation-Controls_EN241205.pdf#page=6)
- Veraltete oder fehlende Netzdaten setzen die Sollwerte für **EINSPEISUNG** und priorisierte ELWAs auf 0 W. Für **OHNE_BATTERIE** müssen die PV- und Hausverbrauchsdaten aktuell sein. Den Wärmepumpen-Sollwert siehst du im Überschuss-Sensor, den ELWA-Sollwert und die Priorität in den Attributen des HTTP-Statussensors. Lege für eine eindeutige Reihenfolge unterschiedliche Prioritäten fest.

## Regelung und Anzeigen

| Ausgang | Verhalten |
| --- | --- |
| Wärmepumpe · EINSPEISUNG | Negativen Netzwert umkehren und auf mindestens 0 W begrenzen. |
| Wärmepumpe · OHNE_BATTERIE | PV-Erzeugung summieren und Hausverbrauch abziehen. Der Sollwert beträgt mindestens 0 W. |
| Wärmepumpe · AUS | Bei eingeschalteter Modbus-Ausgabe alle 5 s 0 W senden. Die ELWA arbeitet unabhängig. |
| ELWA | Den Netzwert umkehren und als vorzeichenbehafteten `pid_power` in Watt senden. |

- Alle Ausgänge rechnen im **5-Sekunden-Takt**. Modbus schreibt jeweils ein einzelnes Holding-Register. Der Registersensor liest den gemeldeten Wert etwa alle **30 Sekunden** aus, auch bei ausgeschalteter Modbus-Ausgabe. Geräte mit identischem Gateway-Host und Port teilen sich eine TCP-Verbindung. Derselbe konfigurierte Ausgang kann jeweils einmal hinzugefügt werden.
- In der Einzelregelung berechnet jedes Gerät seinen Sollwert aus der ausgewählten Messquelle. Bei aktivierten Prioritäten teilen sich die teilnehmenden Geräte am selben Netzsensor den Überschuss.
- Die Wärmepumpe erhält **0 W** bei fehlenden, ungültigen, wiederhergestellten oder seit über **15 Sekunden** ungemeldeten Messwerten. Sollwerte über **65 535 W** ergeben ebenfalls 0 W.
- Die ELWA pausiert bei einem fehlenden, ungültigen oder wiederhergestellten Netzsignal. Wie in der YAML gilt die 15-Sekunden-Grenze nur für die Wärmepumpe. Der HTTP-Status zeigt den letzten Sendeversuch und den Zeitpunkt der letzten bestätigten HTTP-Antwort.
- Der Ausgabeschalter unterbricht ab dem nächsten Zyklus die Befehle für sein Gerät. Der WP-Modus **AUS** sendet bei freigegebener Modbus-Ausgabe aktiv 0 W.

## Tests

Einrichtung und Regelung wurden in Home Assistant 2025.12.0, 2025.12.4 und 2026.11.3 geprüft. Simulierte Gegenstellen bestätigten Modbus-Lesen und -Schreiben sowie den HTTPS-Aufruf. Ein Test an den beiden Geräten steht aus.

```sh
python -m pip install -r tests/requirements.txt
python -m pytest -o asyncio_mode=auto tests
```
