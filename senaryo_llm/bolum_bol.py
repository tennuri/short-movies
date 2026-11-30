"""Var olan bible'ın bölüm dökümünü daha kısa ve daha çok bölüme yeniden böler (karakter/mekân/stil aynı kalır).

Bölümler 1,5–2 dakika ve 1–3 detaylı sahne olacaksa eski bir bölümün olayları birkaç bölüme yayılır. Kimi'ye eski
dökümün olayları numaralı verilir ("1.3" = eski bölüm 1'in 3. olayı); her yeni bölüm hangi eski olayları taşıdığını
`kaynak_olaylar` ile söyler. Doğrulama: her eski olay en az bir kez, sırayı bozmadan kullanılır.

    python bolum_bol.py diziler/kasagi/bible.json --olay-basina 1.5
"""
from __future__ import annotations

import argparse
import json
import shutil
import sys
from pathlib import Path

SISTEM = """Sen bir dizi yapımcısısın. Bir kitaptan uyarlanan dizinin bölüm dökümü uzun bölümlere göre yazıldı. Bölümler artık
1,5–2 dakikalık dikey bölümler olacak: her bölüm 1–3 detaylı sahne (sahne başı 20–120 sn). Sahneler ayrıntılı anlatılacağı
için eski bir bölümün olayları birkaç yeni bölüme yayılmalı.
Kurallar:
- Eski olayların hepsini, sırasını bozmadan kullan. Her yeni bölüm `kaynak_olaylar` ile hangi eski olayları taşıdığını yazar
  ("1.3" = eski bölüm 1'in 3. olayı). Büyük bir olay iki ardışık bölüme bölünebilir; o zaman iki bölümde de yazılır.
- Yeni bölüm başına 1–3 `ana_olaylar` (her biri bir sahne olabilecek somut olay). Olay metnini eski olaydan al, gerekirse
  ayrıntılandır; yeni olay, karakter ya da mekân uydurma.
- Her bölüm kendi başına izlenebilir: ilk saniyelerde merak/çatışma kurabilecek bir anla açılır ve `bitis` alanında bir
  sonraki bölümü izletecek bir anla (cliffhanger) biter. Son bölümün bitişi hikâyenin kapanışıdır.
- `kitap_parcalari`: taşıdığı eski olayların eski bölümlerindeki parça numaraları.
- `baslik` kısa ve merak uyandırıcı; `ozet` 2–3 cümle.
Yalnızca JSON döndür: {"bolum_dokumu": [{"bolum_no": 1, "baslik": "...", "ozet": "...", "kitap_parcalari": [1],
"kaynak_olaylar": ["1.1"], "ana_olaylar": ["..."], "bitis": "..."}]}"""


def eski_olaylar(dokum: list[dict]) -> dict[str, str]:
    return {f"{b['bolum_no']}.{i}": o for b in dokum for i, o in enumerate(b["ana_olaylar"], 1)}


def kullanici_mesaji(bible: dict, hedef_bolum: int) -> str:
    dokum = bible["bolum_dokumu"]
    eski = [{"bolum_no": b["bolum_no"], "baslik": b["baslik"], "kitap_parcalari": b["kitap_parcalari"],
             "olaylar": {f"{b['bolum_no']}.{i}": o for i, o in enumerate(b["ana_olaylar"], 1)}, "bitis": b["bitis"]}
            for b in dokum]
    return (f"Dizi: {bible['title']} — {bible['logline']}\n\nESKİ BÖLÜM DÖKÜMÜ ({len(dokum)} bölüm):\n"
            f"{json.dumps(eski, ensure_ascii=False, indent=1)}\n\nYeni döküm yaklaşık {hedef_bolum} bölüm olsun "
            f"(olayların doğal bölünmesine göre ±2).")


def dogrula(yeni: list[dict], eski: dict[str, str]) -> list[str]:
    hatalar = []
    if [b.get("bolum_no") for b in yeni] != list(range(1, len(yeni) + 1)):
        hatalar.append("bolum_no 1'den kesintisiz olmalı")
    sira = list(eski)
    gorulen, son = set(), -1
    for b in yeni:
        for alan in ("baslik", "ozet", "kitap_parcalari", "kaynak_olaylar", "ana_olaylar", "bitis"):
            if not b.get(alan):
                hatalar.append(f"bölüm {b.get('bolum_no')}: '{alan}' boş")
        if not 1 <= len(b.get("ana_olaylar", [])) <= 3:
            hatalar.append(f"bölüm {b.get('bolum_no')}: {len(b.get('ana_olaylar', []))} ana olay (1–3 olmalı)")
        for o in b.get("kaynak_olaylar", []):
            if o not in eski:
                hatalar.append(f"bölüm {b.get('bolum_no')}: bilinmeyen eski olay {o}")
                continue
            i = sira.index(o)
            if i < son:
                hatalar.append(f"bölüm {b.get('bolum_no')}: {o} sırayı bozuyor")
            son = max(son, i)
            gorulen.add(o)
    eksik = [o for o in sira if o not in gorulen]
    if eksik:
        hatalar.append(f"kullanılmayan eski olaylar: {eksik}")
    return hatalar


def bol(bible: dict, olay_basina: float = 1.5, saglayici: str = "deepseek") -> list[dict]:
    from llm import sor_json

    eski = eski_olaylar(bible["bolum_dokumu"])
    hedef = max(len(bible["bolum_dokumu"]), round(len(eski) / olay_basina))
    mesaj = kullanici_mesaji(bible, hedef)
    cevap, _ = sor_json(SISTEM, mesaj, saglayici)
    hatalar = dogrula(cevap.get("bolum_dokumu", []), eski)
    if hatalar:
        cevap, _ = sor_json(SISTEM, mesaj + "\n\nÖnceki cevabın hataları (düzelt):\n- " + "\n- ".join(hatalar), saglayici)
        hatalar = dogrula(cevap.get("bolum_dokumu", []), eski)
        if hatalar:
            raise ValueError("yeni bölüm dökümü geçersiz: " + "; ".join(hatalar))
    return cevap["bolum_dokumu"]


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Bible bölüm dökümünü kısa bölümlere yeniden böl")
    ap.add_argument("bible", type=Path)
    ap.add_argument("--olay-basina", type=float, default=1.5, help="yeni bölüm başına ortalama eski olay sayısı")
    ap.add_argument("--saglayici", default="deepseek")
    a = ap.parse_args(argv)
    bible = json.loads(a.bible.read_text(encoding="utf-8"))
    yedek = a.bible.with_name(f"{a.bible.stem}_{len(bible['bolum_dokumu'])}bolum.json")
    if not yedek.exists():
        shutil.copy(a.bible, yedek)
    yeni = bol(bible, a.olay_basina, a.saglayici)
    bible["bolum_dokumu"] = yeni
    a.bible.write_text(json.dumps(bible, ensure_ascii=False, indent=2), encoding="utf-8")
    proje = a.bible.with_name("proje.json")
    if proje.exists():
        p = json.loads(proje.read_text(encoding="utf-8"))
        p["bolum_sayisi"] = len(yeni)
        proje.write_text(json.dumps(p, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"{len(eski_olaylar(json.loads(yedek.read_text(encoding='utf-8'))['bolum_dokumu']))} eski olay -> {len(yeni)} bölüm "
          f"(yedek: {yedek.name})")
    for b in yeni:
        print(f"  {b['bolum_no']:2d}. {b['baslik']} — {', '.join(b['kaynak_olaylar'])}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
