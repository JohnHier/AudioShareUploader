# AudioShare Uploader 1.1

Doet alles wat automatisch naar AudioShare gaat, vanaf een pc in de studio of de serverruimte:
- **Bestand bewaken:** uploaden zodra een bestand nieuw of veranderd is.
- **Vaste tijd:** op gekozen dagen en tijdstip uploaden.
- **Opnemen via UDP:** StationPlaylist (of een planner) stuurt START en STOP; de Uploader neemt op van een geluidsingang (bijv. Dante) en uploadt en/of slaat op.

Het werk is verdeeld:
- **Inrichten** gebeurt één keer op de pc zelf (tabblad **Inrichten**): geluidsingangen, mappen, UDP, opnamemap.
- **Bedienen** gebeurt in AudioShare: welke programma's, wanneer en hoe (Recorders → Studio's → **Automatische taken**).

Werkt met AudioShare 1.9.0 of nieuwer. Met een oudere AudioShare werkt hij zoals versie 1.0: taken lokaal op de pc.

## Een programma laten uploaden of opnemen

**1. In AudioShare (admin)**
1. Het programma bestaat onder **Programma's**.
2. **Recorders → Studio's** → de studio van deze pc → vink het programma aan bij *Mag aanleveren voor* → **Programma's opslaan**.
3. In hetzelfde blok, onder **Automatische taken** → **Taak toevoegen**:

| Soort | Vul in |
|---|---|
| Bestand bewaken | Map (naam zoals ingericht op de pc), eventueel een vast bestand, wachttijd |
| Vaste tijd | Map, eventueel een vast bestand, dagen en tijd |
| Opnemen via UDP | Ingang (naam zoals ingericht), roosterblok (dagen, van–tot), maximale duur, wat er na STOP gebeurt (uploaden, opslaan in een map, of allebei) |

Voor alle soorten: uitzenddatum (vandaag, morgen, eerstvolgende uitzenddag, uit de bestandsnaam), titel (`{programma}`, `{datum}`, `{dag}`, `{bestand}`, `{tijd}`), omschrijving. Een bestaande aflevering op dezelfde datum wordt altijd vervangen.

Binnen een minuut haalt de Uploader de taak op. In AudioShare zie je daarna per taak de status, de laatste upload en eventuele fouten, plus het logboek van de Uploader. **Nu uploaden** werkt ook vanuit AudioShare.

**2. Op de pc:** niets, als de ingang of map al is ingericht. Anders eerst op het tabblad **Inrichten** toevoegen.

## Opnemen via UDP

| Commando | Werking | Antwoord |
|---|---|---|
| `START` | Start de taak waarvan het roosterblok nu loopt (5 min speling vooraf) | `OK WAITING DeBlik1 1500` (met vertraging) of `OK RECORDING DeBlik1` |
| `START DeBlik1` | Start de taak van dat programma (slug uit AudioShare), ook buiten het blok | idem |
| `STOP` / `STOP DeBlik1` | Stopt (alle of die ene) opname | `OK STOPPING DeBlik1 2500` of `OK STOPPED DeBlik1 42:17` |
| `STATUS` | Wat er loopt | `OK IDLE` of `OK RECORDING DeBlik1 0:42:17` |

- Fouten: `ERR UNKNOWN_PROGRAM` (geen taak, er wordt niet opgenomen), `ERR ALREADY_RECORDING`, `ERR NOT_RECORDING`, `ERR NO_INPUT`, `ERR BAD_KEY`, `ERR TASK_OFF`.
- Aanhalingstekens rond de slug mogen. Per ingang één opname tegelijk.
- **Vertraging** (Inrichten → UDP): na START begint de opname zoveel milliseconden later; na STOP loopt hij zoveel milliseconden door. STOP terwijl START nog wacht = geen opname (`OK CANCELLED`).
- Komt er geen STOP, dan stopt hij na de maximale duur (melding).
- Opname: 24-bit WAV in de opnamemap, crashveilig. Meldingen bij stilte, een weggevallen ingang en weinig schijfruimte. Na STOP: korte fade, dan uploaden (MP3 320) en/of opslaan (FLAC, WAV of MP3). Het origineel blijft in de opnamemap; opruimen kan na een aantal dagen.
- In AudioShare staat bij de aflevering "bediend door: Automatische opname (taaknaam)".
- Testen kan met de **UDP Tester** of in PowerShell:
  `$u=New-Object Net.Sockets.UdpClient; $b=[Text.Encoding]::UTF8.GetBytes("START"); $u.Send($b,$b.Length,"127.0.0.1",47820)`

## Inrichten (één keer, ter plekke)

Tabblad **Inrichten**, met een beheerwachtwoord dat je de eerste keer kiest.

- **Ingangen:** naam (zoals AudioShare hem ziet), geluidsapparaat, kanaal of kanalenpaar, samplerate. Dante: kies de Dante-geluidskaart, bij voorkeur via *Windows WASAPI*, en het kanalenpaar. **Niveau testen** meet 3 seconden en toont het piekniveau.
- **Mappen:** naam en pad. Alleen uit deze mappen leest de Uploader, en alleen hierin slaat hij op. Netwerkschijven (`Y:\`) werken zoals in Verkenner.
- **UDP:** poort (standaard 47820), toegestane afzenders (een adres zoals 192.168.1.20, een netwerk zoals 192.168.1.* of 192.168.1.0/24, of * voor iedereen; 127.0.0.1 = deze pc), optioneel een sleutel (`key=…` in elk commando), vertraging na START en na STOP in milliseconden.
- **Opnames:** opnamemap, originele WAV's opruimen na zoveel dagen (0 = nooit), melding bij stilte na zoveel seconden.

Hernoem je een ingang of map, zet dan de taken in AudioShare die hem gebruiken om.

## Het venster

- **Taken:** de taken zoals AudioShare ze stuurt (alleen bekijken) met status; **Nu uploaden**. Rechtsboven: of UDP luistert, of wat er wordt opgenomen.
- **Uploads:** de wachtrij met voortgang; mislukte uploads opnieuw proberen.
- **Logboek:** groen = gelukt, oranje = waarschuwing, rood = fout. Gaat ook naar AudioShare.
- **Inrichten:** zie hierboven.
- **Koppeling:** studio, programma's, automatisch starten, Uploader afsluiten.

Het kruisje sluit alleen het venster; de Uploader werkt door (icoon bij de klok). Afsluiten: rechtsklik op het icoon → **Afsluiten**. Lopende opnames worden dan netjes afgesloten.

## Installeren (nieuwe studio)

1. AudioShare → **Recorders → Studio's** → studio aanmaken (bijv. "Server Studio 2"), programma's aanvinken → **Uploader downloaden**.
2. Pak de zip uit in een vaste map, bijv. `C:\AudioShareUploader\`.
3. Log in op Windows met de gebruiker die bij de audiobestanden en de Dante-geluidskaart kan.
4. Dubbelklik op `AudioShareUploader.exe` (Windows-waarschuwing: **Meer informatie → Toch uitvoeren**). Hij koppelt zichzelf met het koppelbestand uit de zip.
5. Tabblad **Inrichten**: wachtwoord kiezen, ingangen en mappen toevoegen, UDP instellen. Sta UDP-poort 47820 toe in de Windows Firewall als StationPlaylist op een andere pc draait.
6. Taken maken in AudioShare.

Hij start voortaan vanzelf als deze Windows-gebruiker inlogt; laat de pc na een herstart automatisch inloggen. Beheerrechten zijn niet nodig.

## Overstappen

**Van 1.0:** Uploader afsluiten, exe vervangen, starten. De lokale taken gaan bij de eerste verbinding één keer naar AudioShare (als daar voor deze studio nog geen taken staan); hun bronpaden worden benoemde mappen. Daarna stel je taken alleen nog in AudioShare in. Wat al geüpload was, wordt niet opnieuw geüpload.

**Van de automatische modus van de Studio Recorder (0.9):** eerst de Uploader inrichten en de UDP-taken in AudioShare maken (zelfde slugs en roosterblokken), testen met de UDP Tester, en pas dan de automatische modus in de Recorder uitzetten. Zolang de Recorder op poort 47820 luistert, meldt de Uploader dat de poort bezet is.

## Meldingen

AudioShare mailt het meldingsadres bij: een mislukte upload, een upload die al een uur niet lukt, geen nieuw bestand op een vaste tijd, een bron die niet gevonden wordt (max. één keer per dag), een opname die niet start, stilte, een weggevallen ingang, weinig schijfruimte, en als de Uploader 30 minuten offline is.

## Beveiliging

- Koppeling als **studio**: de sleutel geeft alleen toegang tot de programma's van die studio en is in AudioShare met één klik in te trekken. Op de pc staat hij in Windows Credential Manager.
- AudioShare kan de pc alleen laten werken met de ingangen en mappen die hier zijn ingericht; nooit met een willekeurig pad.
- UDP alleen van toegestane afzenders, optioneel met sleutel. Verder staat er geen poort open.

## Beheer

- Gegevens: `C:\ProgramData\AudioShareUploader\` (`settings.json`, `inrichting.json`, `remote.json` = laatst ontvangen taken, `tasks.json` = status per taak, `uploads.json` = wachtrij en logboek, `werk\`).
- Bijwerken: Uploader afsluiten, exe vervangen, starten.

## Bouwen (ontwikkelaar)

Python 3.12 of 3.13 op Windows met "Add python.exe to PATH". Dubbelklik `build_exe.bat`; de exe komt in `dist\`.

Onderdelen: `requests`, `miniaudio` + `lameenc` (MP3), `mutagen`, `sounddevice` (geluidsingang, PortAudio zit erin), `soundfile` (FLAC), `numpy`, `pystray` + `pillow`, Tkinter.

Code in `ausu\`: `engine.py` (de lus, opnemen via UDP, verwerken), `remote.py` (taken uit AudioShare, status terugmelden, overstap), `udp.py`, `recorder.py` (ingang → WAV, bewaking), `wavwriter.py`, `inrichting.py`, `rules.py`, `uploads.py`, `api.py`, `media.py`, `store.py`, `gui.py`. Tests: `python -m pytest tests` (de tests tegen AudioShare draaien als `AUDIOSHARE_DIR` naar de AudioShare-code wijst).
