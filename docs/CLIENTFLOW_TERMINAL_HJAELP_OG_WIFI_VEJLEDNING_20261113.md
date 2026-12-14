# ClientFlow – vejledning til terminalens hjælpescripts

**Gælder:** kildekoden efter #623, med I335-opdatering. Oprindelig vejledning fra 13. november 2026 er historisk; verificér faktisk deployet frontend og klientrelease før brug. Nye hjælpere verificeres på fysisk overvåget testklient under almindelig releaseproces, aldrig separat pilotrelease.

## Før du vælger et hjælpescript

1. Vælg først **Supportkommandoer** i Remote Terminal. Åbn **»Hvornår skal jeg bruge denne?«** ved den relevante kommando, og læs hele vejledningen.
2. **Indsæt** placerer kommandoen i terminalen til gennemgang. **Kopiér** kopierer uden at køre. **Kør** sender kommandoen til terminalen og starter den.
3. **Kun læsning** betyder ingen tilsigtet ændring af klientens tilstand. Det er stadig muligt at vise interne adresser og driftslogs, som skal kontrolleres inden deling.
4. **Gemmer WiFi-profil** skriver til NetworkManagers beskyttede systemprofilmappe, men aktiverer ikke netværket. **Kan afbryde fjernadgang** betyder et aktivt netværksskift – brug ikke dette uden fysisk nødadgang og aftalt servicevindue.
5. **Admin** kræver gyldig Admin-terminal/step-up. En advarsel i journalen betyder ikke automatisk, at en service er defekt; sammenhold journal, systemd og den faktiske funktion.

## Hurtig fejlsøgning – hvilket script skal jeg vælge?

| Situation | Start med | Følg op med | Hvorfor |
|---|---|---|---|
| Klienten er offline i Control Room | Netværk, DNS, tid og backend | ClientFlow samlet status; Status/System logs | Adskil fysisk uplink, DNS, HTTPS-backend og statusagent. |
| Browseren åbner ikke eller lukker forkert | Display / kiosk browser | Display/browser logs | Sammenhold browserens ønskede og faktiske status med internetgate. |
| Cookie-dialogen vises efter refresh-timer | Display / kiosk browser | Display/browser logs | Undersøg timer og Browser Guards geninstallation efter reload. Accepter ikke samtykke automatisk. |
| Livestream er sort eller langsom | Livestream v2 status | Livestream logs | Se både ønsket processtatus og HLS-fremdrift; `active` er ikke nok. |
| Remote Desktop fryser | Remote Desktop status | Remote Desktop logs; Netværk, DNS, tid og backend | Afklar capture-problem versus tabt WebSocket. |
| Remote Terminal fejler | Terminal status | Terminal logs | Find agent-, broker- og PTY-fejl. |
| Ny version er ikke installeret | Aktiv release / updater | ClientFlow samlet status; Rollbackrapportering / outbox | Kontrollér aktiv release og opdateringsforløb, uden at udløse opdatering. |
| Systemet er langsomt eller løber tør for plads | Disk, RAM og oppetid | Ubuntu / APT health | Undersøg ressourcer og eventuelle pakkefejl. |
| WiFi er væk eller ustabilt | WiFi / NetworkManager diagnose | WiFi udfald og recovery | Fastslå radio, interface, signal, DNS, afbrydelser og recovery. |
| Du skal tilføje et ekstra WiFi | WiFi / NetworkManager diagnose | Tilføj WiFi-profil (uden aktivering) | Gem profilen sikkert uden at flytte den aktive rute. |
| Du vil afprøve en ny WiFi-profil | Planlæg fysisk fallback og servicevindue | Test gemt WiFi (auto-rollback) | Aktivt skift kan straks afbryde Remote Terminal. |

## De tre WiFi-arbejdsgange

### A. Fjernfejlsøgning – kun læsning

Kør **WiFi / NetworkManager diagnose** først. Den viser WiFi-interface, aktuelle forbindelser, kendte netværk, signal, routing og DNS uden at oprette eller aktivere profiler. Brug derefter **WiFi udfald og recovery**, hvis fejlen opstod for nylig; den analyserer de seneste 30 minutter. Logs kan ikke bevise, hvem der betjente WiFi-kontrollen, uden passende proces-/brugerdata. Skjul interne netværksnavne/IP-adresser før deling.

### B. Tilføj nyt netværk uden at risikere den aktive forbindelse

Kør **Tilføj WiFi-profil (uden aktivering)** i Admin-terminal. Hav WiFi-interface, SSID og WPA2/WPA3-personlig adgangskode klar. Password indtastes interaktivt og vises ikke på skærmen; skriv **OPRET** for at gemme. Ved succes vises `WIFI_PROFILE_STAGED=PASS`, `PROFILE_UUID=...`, `AUTOCONNECT=no` og `ACTIVE_CONNECTION_UNCHANGED=yes`. Gem UUID til en senere fysisk overvåget test. **Denne kommando skifter ikke netværk og aktiverer ikke autoconnect.** Virksomheds-WiFi med 802.1X understøttes ikke af den aktuelle hjælper.

### C. Afprøv gemt WiFi med checkpoint – risiko for fjernadgang

Udfør **kun** denne test, hvis nogen fysisk kan gendanne forbindelse ved fejl. Kør **Test gemt WiFi (auto-rollback)** i Admin-terminal og indtast UUID/interface. Godkend først med **TEST**. NetworkManager opretter checkpoint med 120 sekunders timeout og skifter aktivt til den nye profil. Remote Terminal og Remote Desktop kan lukke midt i testen. Bekræft kun med **Yes**, hvis både internet, routing og genoprettet fjernadgang reelt er verificeret. Uden bekræftelse forsøger NetworkManager rollback. Denne mekanisme beskytter ikke mod alle fejl (bl.a. strømsvigt, driverfejl eller firmwareproblemer). Profilen forbliver `autoconnect=no`; en permanent plan for prioritet/fallback kræver særskilt godkendelse.

## Beslutninger for kataloget

- **Bevar de 21 registrerede hjælpere i den aktuelle kildekode:** Hver har et særskilt kontrolområde. Den nye menu viser ikke længere rå bash-kode som eneste forklaring.
- **Ingen sletninger uden dokumenteret overlap eller fejl:** `ClientFlow samlet status` er overblik; målrettede helpers er nødvendige til dybere diagnose. Loghjælperne undersøger andre tids- og procesforløb end statuskommandoerne.
- **Ingen tavse ændringer:** Diagnostik og loglæsning er adskilt fra WiFi-profilskrivning og aktiv netværkstest. WiFi-test kræver menneskelig bekræftelse.
- **Statisk verificering er ikke fysisk godkendelse:** Bash-syntaks, sikrede parametre og UI-kontrakter testes automatisk. Den faktiske WiFi-oprettelse, checkpoint, rollback og kiosk-recovery skal verificeres på Ubuntu 26.04-testklienten før produktion.

## Status og udrulning

#623 rettede konkret Bash IFS-trim af SSID og adgangskode samt GLib-keyfile whitespace-kodning. Bogstavelige mellemrum, tabulatorer og backslash bevares i genererede keyfiles; eksisterende adgangs- og rollbackkrav er uændrede. Regressionen bruger de faktiske Bash-linjer med syntetiske værdier. CI 49164349200 og main CI 49164987968 passerede. Det er ikke bevis for faktisk NetworkManager-aktivering, SSID/PSK-roundtrip på fysisk klient eller fungerende rollback. Udfør sådanne prøver kun med fysisk fallback og aftalt servicevindue. Ingen release-pilot eller direkte patch af aktiv klient. Den tidligere Mutter/PipeWire-fejl er separat historisk evidens.

## I335 — komplet kildekatalog og kendte begrænsninger
Kilde: `frontend/src/pages/clientdetailspage/terminal/ClientTerminalDialog.jsx` og `wifiSupportCommands.mjs`.
| Hjælper | Formål / kontrol |
| --- | --- |
| ClientFlow samlet status | Tværgående status |
| Display / kiosk browser | Runtime, browser og fullscreen |
| Rollbackrapportering / outbox | Holdbar rapportering, timer og kø; ikke retry |
| Aktiv release / updater | Eksakt installeret release og opdateringstilstand |
| Livestream v2 status | Producer/uploader og publikationsfremdrift |
| Terminal status | Agent/broker/PTY |
| Remote Desktop status | Transport og aktuel session |
| Aktive ClientFlow units | Systemd service/socket/target-inventory |
| Ubuntu / APT health | Pakke- og opdateringsstatus |
| Disk, RAM og oppetid | Ressourcepres |
| Netværk, DNS, tid og backend | Uplink, navneopslag, tid og HTTP |
| WiFi / NetworkManager diagnose | Læsning uden tvungen rescan |
| WiFi udfald og recovery | Afgrænsede hændelser |
| Tilføj WiFi-profil (uden aktivering) | Admin, interaktiv TTY, 0600, autoconnect=no |
| Test gemt WiFi (auto-rollback) | Admin, checkpoint 120 s, fysisk fallback, TEST/Yes |
| Display/browser logs | Afgrænset displayjournal |
| Status/System logs | Afgrænset statusjournal |
| Livestream logs | Afgrænset mediajournal |
| Livestream / PipeWire årsagsdiagnose | Målrettet årsagsdiagnose; læs UI-vejledningen |
| Terminal logs | Afgrænset terminaljournal |
| Remote Desktop logs | Afgrænset RD-journal |

Fysisk gennemløb af alle 21 er ikke dokumenteret. Registrér konkret fejlet hjælper, eksakt version, tid, forventet/faktisk adfærd og anonymiseret fejluddrag i #613/#614. Skeln kendt rettet I333-kodefejl fra ubekræftede øvrige scriptsfejl; ingen påstand om at alle scripts virker. Læs altid UI-adgangs- og effektmarkering. Ingen sletning alene pga. overlappende statusfelter.
