# Cultură Ovală – AI Video Studio

Aplicație web pentru montaj video automat al filmărilor de rugby, utilizabilă integral de pe telefon
(Android, din Chrome). Lucrează **exclusiv cu materialele tale**: fără imagini generate, fără voci
artificiale, fără subtitrări automate.

## Ce face

| Funcție | Cum este realizată |
|---|---|
| Încărcare MP4/MOV, mai multe deodată | încărcare pe bucăți de 8 MB, se reia automat dacă pică internetul |
| Selecția celor mai bune momente | OpenCV: claritate, acțiune (cu compensarea mișcării camerei), expunere, tremur, zgomotul publicului |
| Montaj cinematic, tranziții | FFmpeg `xfade` / `acrossfade` (fade, glisare, zoom, flash înainte de reluări) |
| Color grading + corecție expunere | 8 stiluri (cinematic, natural, vibrant, dramatic, cald, rece, alb-negru, vintage) + corecție gamma automată per segment; filmările HDR de pe telefon sunt convertite corect |
| Stabilizare | `vidstab` în 2 treceri, aplicat automat doar unde camera tremură |
| Slow motion + speed ramping | încetinire lină în jurul fazei-cheie (real la filmări 60/120/240 fps, interpolat la 30 fps) |
| Sincronizare cu muzica | detecție tempo/bătăi (flux spectral + programare dinamică); tăieturile cad pe beat |
| Atmosfera originală | sunetul original se păstrează și se mixează cu muzica (muzica se retrage ușor la impacturi și strigătele publicului), normalizare -14 LUFS |
| Intro, outro, logo, watermark, titluri animate | `drawtext` / `overlay` animate, cu diacritice românești |
| Durată 15 s – 10 min; 9:16, 16:9, 4:5, 1:1 | la schimbarea formatului, decupajul urmărește acțiunea (sau cadru întreg pe fundal estompat) |
| Export Full HD și 4K | H.264 High, AAC 192k, `faststart` (compatibil Instagram/TikTok/YouTube/WhatsApp) |
| Descriere în limbaj natural | interpretor local în română (gratuit), îți arată exact ce a înțeles |
| Previzualizare | randare rapidă la rezoluție mică, identică ca montaj |
| Descărcare pe telefon | buton „Descarcă” + „Distribuie” (direct în Instagram, TikTok, WhatsApp, Galerie) |

## Structură

```
studio/
  app/
    main.py       serverul web (API) – FastAPI
    media.py      FFmpeg/FFprobe: citire fișiere, progres
    analyzer.py   analiza filmărilor (OpenCV)
    beats.py      detecția ritmului muzicii
    settings.py   setări + interpretarea descrierii în română
    planner.py    alegerea fazelor și construirea planului de montaj
    renderer.py   randarea video (FFmpeg)
    store.py      proiecte pe disc + coada de procesare
  web/            interfața pentru telefon (HTML/CSS/JS, instalabilă ca aplicație)
  Dockerfile      pentru Hugging Face Spaces sau orice server
  run.sh          pornire
```

## Pornire rapidă (pe orice calculator/server cu Linux)

```bash
sudo apt install ffmpeg fonts-inter
pip install -r studio/requirements.txt
STUDIO_PIN=1234 studio/run.sh        # apoi deschide http://ADRESA:8000
```

## Variante de găzduire gratuită (folosire de pe telefon)

1. **GitHub Codespaces** (recomandat pentru început, privat): din repository → *Code* → *Codespaces* →
   *Create codespace*. Totul se instalează automat (`.devcontainer/`), studioul pornește și se
   deschide adresa privată (portul 8000), accesibilă doar cu contul tău GitHub.
2. **Hugging Face Spaces** (adresă permanentă): un Space **privat** de tip Docker, cu conținutul
   folderului `studio/`. Setează `STUDIO_PIN` în *Settings → Variables and secrets*.

## Siguranță

* Fișierele video **nu** se salvează în repository (`.gitignore` le blochează); stau doar pe serverul
  care rulează aplicația și se șterg automat după `STUDIO_RETENTION_DAYS` zile (implicit 7).
* Setează `STUDIO_PIN` oricând adresa aplicației poate fi accesată de alții.
