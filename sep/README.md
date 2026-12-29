# 1LAB CAD Separare — serviciul de calcul

Proiect Vercel separat (`1lab-sep`, rădăcina `sep/`). Rulează separarea „Blender simplă” pe compartimente,
fiecare sub 4 GB: `sep_analyze` → `sep_tile0..3` (în paralel) → `sep_assemble` (asamblare, verificări, ZIP).
Fișierele trec doar prin linkuri Blob semnate de 1lab (fără token Blob aici). Biletele sunt semnate HMAC cu `SEP_SECRET`
(aceeași valoare în 1lab și aici). Fiecare segment are funcția lui, ca să nu împartă memoria aceleiași instanțe.
