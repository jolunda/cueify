@echo off
rem Startar Cueify i offlinelaget: styr Spotify-appen pa den har datorn via Spicetify.
cd /d "%~dp0"
python -m streamlit run app_v0_4_0.py --server.port 8501 --server.headless false --browser.gatherUsageStats false -- offline
pause
