# AudioShare Uploader 1.0 (Python)

Uploadt programma's automatisch naar AudioShare vanaf een pc in de studio: op een vaste tijd, of zodra een bestand vernieuwd is. Het is een gewoon Windows-programma met een eigen venster, net als het Studio Script. Sluit je het venster, dan werkt hij door op de achtergrond, met een icoon rechtsonder bij de klok.

Op afstand instellen gaat via een remote desktop (AnyDesk, Extern bureaublad). Er is geen webinterface meer.

## In het kort: een programma laten uploaden

**1. In AudioShare (als admin)**
1. Staat het programma er nog niet? Maak het aan onder **Programma's**.
2. Ga naar **Recorders → Studio's**, open de studio van deze pc (bijv. "Server Studio 2") en **vink het programma aan**.

**2. In de Uploader**
1. Open het venster: dubbelklik op het icoon rechtsonder bij de klok, of start `AudioShareUploader.exe` nog een keer.
2. Tabblad **Koppeling en instellingen** → **Programma's verversen**. Het nieuwe programma moet nu in de lijst staan.
3. Tabblad **Taken** → **Nieuwe taak**. Vul in:

| Veld | Uitleg |
|---|---|
| Naam van de taak | Vrij te kiezen, staat in AudioShare als "bediend door: Automatische upload (naam)" |
| Programma | Uit de lijst die AudioShare voor deze studio toestaat |
| Bron | **Eén vast bestand**, of **een map** (dan neemt hij het nieuwste audiobestand: MP3, WAV, FLAC of OGG). Netwerkschijven zoals `Y:\` werken zoals in Verkenner |
| Wanneer uploaden | **Bewaken**: zodra het bestand nieuw of veranderd is. **Vaste tijd**: op de aangevinkte dagen en het tijdstip |
| Wachttijd | Zo lang moet een bestand ongewijzigd zijn (standaard 60 s), zodat een half weggeschreven opname niet meegaat |
| Uitzenddatum | Vandaag, morgen, de eerstvolgende uitzenddag (vandaag telt mee), of uit de bestandsnaam (`2026-11-14`, `20261114`, `14-11-2026`) |
| Titel | Sjabloon met `{programma}`, `{datum}`, `{dag}`, `{bestand}` |

Onderaan het venster zie je meteen welk bestand hij nu zou uploaden, met welke titel en voor welke datum.

4. **Opslaan.**

**Goed om te weten**
- Bij een nieuwe taak, of als je de bron verandert, telt het bestand dat er nu al staat als verstuurd. Wil je dat bestand toch uploaden: kies de taak en klik op **Nu uploaden**.
- Staat er al een aflevering op die datum, dan wordt die vervangen.
- Een bestand met dezelfde inhoud wordt niet nog een keer voor dezelfde datum geüpload.
- Voldoet een bestand niet aan de normen (WAV, FLAC, OGG, of een MP3 met een te lage bitrate), dan zet de Uploader het om naar MP3 320 kbps. Het origineel wordt nooit veranderd, verplaatst of verwijderd.
- Een geplande upload die meer dan 6 uur gemist is (pc stond uit), wordt overgeslagen en in het logboek gezet.

## Het venster

- **Taken**: alle taken met hun laatste upload en status. Dubbelklik om te bewerken. Rood = er is iets mis (de melding staat erbij), grijs = taak staat uit.
- **Uploads**: de wachtrij met voortgangsbalk. Een mislukte upload kun je **opnieuw proberen**.
- **Logboek**: alles wat er gebeurt; groen = gelukt, oranje = waarschuwing, rood = fout.
- **Koppeling en instellingen**: met welke studio hij gekoppeld is, de programma's, automatisch starten, en **Uploader afsluiten**.

Het kruisje sluit alleen het venster; de Uploader werkt door. Echt afsluiten: rechtsklik op het icoon bij de klok → **Afsluiten**, of de knop in het laatste tabblad.

## Installeren (nieuwe studio)

1. In AudioShare (admin): **Recorders → Studio's**. Maak een studio aan (bijv. "Server Studio 2"), vink de programma's aan en klik op **Uploader downloaden**.
2. Pak de zip uit in een vaste map, bijv. `C:\AudioShareUploader\`.
3. Log in op Windows met de gebruiker die bij de audiobestanden kan (dezelfde schijven, zoals `Y:`).
4. Dubbelklik op `AudioShareUploader.exe`. Waarschuwt Windows ("Windows heeft uw pc beveiligd")? Klik op **Meer informatie → Toch uitvoeren**.
5. Hij koppelt zichzelf met het koppelbestand uit de zip. Kijk op het tabblad **Koppeling en instellingen** of de studio en de programma's kloppen.
6. **Taken → Nieuwe taak.**

Daarna start hij vanzelf als deze Windows-gebruiker inlogt (in het systeemvak). Zorg dat de pc na een herstart automatisch inlogt. Beheerrechten zijn niet nodig.

Zit er geen koppelbestand bij, of is het verlopen? Tabblad **Koppeling en instellingen** → **Koppelen met bestand…** of **Koppelen met code…**.

## Overstappen van de vorige versie (met webinterface)

1. Sluit de oude versie af: `http://localhost:8470` → Instellingen → **Uploader afsluiten**.
2. Zet de nieuwe `AudioShareUploader.exe` op de plek van de oude.
3. Dubbelklik erop.

Taken, koppeling en logboek blijven bewaard (zelfde datamap). Ook automatisch starten neemt hij over. Draait de oude versie nog, dan meldt de nieuwe dat en start hij niet, zodat ze niet allebei gaan uploaden.

Stond de oude versie als **service** geïnstalleerd (0.1/0.2)? Dan eerst in een opdrachtprompt als administrator: `AudioShareUploader.exe uninstall` met de oude exe, en daarna opnieuw koppelen.

## Meldingen

Problemen gaan naar AudioShare, en AudioShare mailt ze naar het meldingsadres uit de platforminstellingen: een mislukte upload, een upload die al een uur niet lukt, geen nieuw bestand op een vaste tijd, en een bron die niet gevonden wordt (maximaal één keer per dag). Alles staat ook in het **Logboek**.

## Beveiliging

- De koppeling is een **studio**: de sleutel geeft alleen toegang tot de programma's van die studio en is in AudioShare met één klik in te trekken.
- De sleutel staat in Windows Credential Manager van de ingelogde gebruiker (versleuteld door Windows), niet in een bestand.
- Het koppelbestand werkt één keer en krijgt daarna de extensie `.gebruikt`.
- Er staat geen poort open naar het netwerk; de Uploader praat alleen met AudioShare (HTTPS).

## Beheer

- Gegevens: `C:\ProgramData\AudioShareUploader\` (`settings.json`, `tasks.json`, `uploads.json` met wachtrij en logboek, `werk\` voor omgezette kopieën). Knop **Datamap openen** in het laatste tabblad.
- Bijwerken: Uploader afsluiten, exe vervangen, dubbelklikken.

## Bouwen (voor de ontwikkelaar)

Python 3.12 of 3.13 op Windows, met "Add python.exe to PATH". Dubbelklik `build_exe.bat`: die installeert de onderdelen en PyInstaller en zet de exe in `dist\`.

Onderdelen: `requests` (AudioShare), `miniaudio` + `lameenc` (omzetten naar MP3), `mutagen` (duur en bitrate lezen), `pystray` + `pillow` (icoon bij de klok), Tkinter (venster).

Code in `ausu\`: `rules.py` (bron, datum, titel, planning), `engine.py` (de lus), `uploads.py` (wachtrij, opnieuw proberen, vervangen), `api.py` (Maker API), `media.py` (controleren en omzetten), `store.py` (instellingen, taken, Credential Manager), `gui.py` (het venster). Tests: `python -m pytest tests`.
