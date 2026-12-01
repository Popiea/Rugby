#!/usr/bin/env bash
# Pornește studioul. Variabile opționale:
#   PORT=8000                 portul serverului
#   STUDIO_PIN=1234           cod de acces (recomandat dacă adresa e publică)
#   STUDIO_DATA=/cale/date    unde se salvează proiectele
#   STUDIO_RETENTION_DAYS=7   după câte zile de inactivitate se șterg proiectele
#   STUDIO_MAX_UPLOAD_GB=8    dimensiunea maximă a unui fișier încărcat
cd "$(dirname "$0")"
exec python3 -m uvicorn app.main:app --host 0.0.0.0 --port "${PORT:-8000}" --timeout-keep-alive 120
