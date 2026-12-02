# Cueify offline (Windows)

I offlineläget körs Cueify på den egna datorn och styr Spotify-appen direkt via ett
Spicetify-tillägg. Inget går över internet, så nedladdade låtar fungerar i Spotifys
offlineläge och ingen annan enhet kan ta över uppspelningen.

> Spicetify är ett inofficiellt verktyg som ändrar Spotify-appen. Det kan sluta fungera när
> Spotify uppdateras, och Spotify stöder inte ändringar av appen. Testa alltid före en show.

## Engångsinstallation

1. **Spotify från spotify.com.** Spicetify fungerar inte med Spotify från Microsoft Store.
2. **Python-paketen.** Öppna en terminal i cueify-mappen och kör:
   ```
   pip install -r requirements.txt
   ```
3. **Spicetify.** Öppna PowerShell (inte som administratör) och kör:
   ```
   iwr -useb https://raw.githubusercontent.com/spicetify/cli/main/install.ps1 | iex
   ```
4. **Cueify-tillägget.** Kopiera `spicetify\cueify-bridge.js` till
   `%APPDATA%\spicetify\Extensions\` och kör sedan i PowerShell:
   ```
   spicetify config extensions cueify-bridge.js
   spicetify apply
   ```
   Spotify startar om med tillägget aktivt.

## Förberedelse (med internet)

1. Ladda ned spellistan i Spotify (nedladdningspilen vid spellistan).
2. Dubbelklicka på **Cueify offline.bat**. Cueify öppnas i webbläsaren på `localhost:8501`.
3. Kontrollera att det står **🟢 Spotify anslutet** uppe till höger.
4. Klistra in länken till spellistan, tryck **Hämta spellista** och fyll i starttiderna.
   Tiderna sparas i `cues\offline.json` på datorn.

## Vid showen (utan internet)

1. Starta Spotify och slå på offlineläget: menyn **⋯ → Arkiv → Offlineläge**.
2. Dubbelklicka på **Cueify offline.bat** och hämta spellistan igen. Tiderna finns kvar.
3. Tryck **🔒 Starta showläge**. Mellanslag är GO och STOPP som vanligt.

## Bra att veta

- Spotify kräver att datorn är online minst var 30:e dag för att nedladdningarna ska fortsätta fungera.
- **Efter en Spotify-uppdatering** försvinner tillägget. Kör då `spicetify backup apply` i PowerShell.
  Stäng gärna av automatiska uppdateringar inför en show, eller testa samma dag.
- **🔴 Spotify inte anslutet:** kontrollera att Spotify är igång och att `spicetify apply` har körts.
  Tillägget försöker ansluta varannan sekund.
- **"Kunde inte öppna port 8974":** Cueify är redan igång i ett annat fönster. Stäng det.
