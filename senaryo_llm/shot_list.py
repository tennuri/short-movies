"""Shot list modülü: sahne senaryosunu video modelinin üreteceği planlara böler.

Komutlar:
  prompt     sahne senaryosu (+ tür ayarları) -> Shot list LLM mesajları
  isle       LLM cevabını doğrula, video prompt'larını ekle -> shots_<sahne>.json
  birlestir  sahne shot dosyalarını bölüm dosyasına birleştir (mevcut bolum1.json formatı)

Kullanım:
    python shot_list.py prompt sahne.json --tur tur_ayarlari.json
    python shot_list.py isle cevap.json sahne.json --tur tur_ayarlari.json --cikti shots_S02.json
    python shot_list.py birlestir plan.json shots_S02.json shots_S03.json --cikti bolum1.json

Pipeline içinden:
    from shot_list import prompt_olustur, dogrula_shot, video_hazirla, birlestir

Çıkış kodu (isle): 0 geçti, 1 hata var, 2 dosya okunamadı.
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

import jsonschema

KLASOR = Path(__file__).parent
SEMA = KLASOR / "shot_list.schema.json"
SISTEM = KLASOR / "shot_sistem_prompt.md"

KONUSMA_HIZI = 2.3          # saniyede kelime
SURE_TOLERANSI = 0.25
AZAMI_PLAN_SN = 6.0
GENIS_KADRAJ = {"extreme wide shot", "wide shot", "medium wide shot"}
KAMERA_TERIMI = re.compile(
    r"\b(close-up|closeup|wide shot|medium shot|zoom|pan|tilt|dolly|tracking shot|camera|frame|shot)\b", re.I
)
TURKCE_HARF = re.compile(r"[çğıöşüÇĞİÖŞÜ]")


def _oku(yol: Path) -> str:
    return yol.read_text(encoding="utf-8")


def _kelime(metin: str) -> int:
    return len(metin.split())


def _tur_sahnesi(tur_ayarlari: dict | None, sahne_id: str) -> dict | None:
    if not tur_ayarlari:
        return None
    return next((s for s in tur_ayarlari["sahneler"] if s["sahne_id"] == sahne_id), None)


# ---------------------------------------------------------------- 1) prompt

def prompt_olustur(sahne: dict, tur_ayarlari: dict | None = None,
                   azami_plan_sn: float = AZAMI_PLAN_SN) -> dict[str, str]:
    sistem = _oku(SISTEM).replace("{{SEMA}}", _oku(SEMA).strip())
    b = sahne["baslik_satiri"]
    parcalar = [
        f"# Sahne {sahne['sahne_id']} — {b['ic_dis']} {b['mekan_id']}, {b['zaman']}",
        f"Senaryodaki toplam süre: {sahne['toplam_sure_sn']} sn. azami_plan_sn: {azami_plan_sn}",
    ]
    t = _tur_sahnesi(tur_ayarlari, sahne["sahne_id"])
    if t:
        parcalar.append(
            f"Tür ayarları: baskın {t['baskin_tur']}, enerji {t['enerji']}, "
            f"önerilen kamera: {t['video_prompt_eki']}"
        )
    parcalar += ["", "# Senaryo satırları", ""]
    for s in sahne["satirlar"]:
        no = s["satir_no"]
        if s["tip"] == "aksiyon":
            kim = ", ".join(s.get("karakter_idler", [])) or "-"
            parcalar.append(f"{no}. [aksiyon | {s['tahmini_sure_sn']} sn | görünen: {kim}] {s['metin']}")
        elif s["tip"] == "diyalog":
            ek = f", {s['yonerge']}" if s.get("yonerge") else ""
            kaynak = s.get("ses_kaynagi", "ekranda")
            parcalar.append(
                f"{no}. [diyalog | {s['tahmini_sure_sn']} sn | {s['karakter_id']} | ton: {s['ton']}{ek} | {kaynak}] "
                f"\"{s['replik']}\""
            )
        else:
            parcalar.append(f"{no}. [geçiş] {s['gecis']}")
    parcalar += [
        "",
        f"Bu sahneyi planlara böl. dizi_id \"{sahne['dizi_id']}\", bolum_no {sahne['bolum_no']}, "
        f"sahne_id \"{sahne['sahne_id']}\". Yalnızca JSON döndür.",
    ]
    return {"system": sistem.strip() + "\n", "user": "\n".join(parcalar)}


# ---------------------------------------------------------------- 2) doğrula

def dogrula_shot(cevap: dict, sahne: dict, azami_plan_sn: float = AZAMI_PLAN_SN) -> tuple[list[str], list[str]]:
    hatalar: list[str] = []
    uyarilar: list[str] = []

    sema = json.loads(_oku(SEMA))
    sema_hatalari = sorted(jsonschema.Draft202012Validator(sema).iter_errors(cevap),
                           key=lambda e: list(map(str, e.path)))
    for e in sema_hatalari:
        hatalar.append(f"şema: {'/'.join(map(str, e.path)) or '(kök)'}: {e.message}")
    if sema_hatalari:
        return hatalar, uyarilar

    for alan in ("dizi_id", "bolum_no", "sahne_id"):
        if cevap[alan] != sahne[alan]:
            hatalar.append(f"{alan} sahne senaryosuyla eşleşmiyor")

    shots = cevap["shots"]
    satirlar = {s["satir_no"]: s for s in sahne["satirlar"]}
    icerik = {n for n, s in satirlar.items() if s["tip"] != "gecis"}
    diyaloglar = {n: s for n, s in satirlar.items() if s["tip"] == "diyalog"}
    sahnedeki_karakterler = {k for s in sahne["satirlar"] for k in s.get("karakter_idler", [])} | {
        s["karakter_id"] for s in diyaloglar.values()
    }

    if [s["shot"] for s in shots] != list(range(1, len(shots) + 1)):
        hatalar.append("shot numaraları 1'den başlayıp kesintisiz artmalı")

    kapsanan: set[int] = set()
    replik_sayaci: dict[int, int] = {}
    for sh in shots:
        no = sh["shot"]
        if sh["scene"] != sahne["sahne_id"]:
            hatalar.append(f"shot {no}: scene '{sh['scene']}' ≠ {sahne['sahne_id']}")
        if sh["location"] != sahne["baslik_satiri"]["mekan_id"]:
            hatalar.append(f"shot {no}: location '{sh['location']}' sahnenin mekânı değil")
        for k in sh["characters"]:
            if k not in sahnedeki_karakterler:
                hatalar.append(f"shot {no}: '{k}' bu sahnede yok")
        for n in sh["kaynak_satirlar"]:
            if n not in satirlar:
                hatalar.append(f"shot {no}: kaynak satır {n} senaryoda yok")
            elif satirlar[n]["tip"] == "gecis":
                uyarilar.append(f"shot {no}: kaynak satır {n} bir geçiş")
            kapsanan.add(n)

        d = sh["dialogue"]
        if d:
            eslesen = [n for n in sh["kaynak_satirlar"] if n in diyaloglar
                       and diyaloglar[n]["replik"] == d["line"] and diyaloglar[n]["karakter_id"] == d["speaker"]]
            if not eslesen:
                hatalar.append(f"shot {no}: replik senaryodaki hiçbir diyalogla birebir eşleşmiyor: \"{d['line']}\"")
            for n in eslesen:
                replik_sayaci[n] = replik_sayaci.get(n, 0) + 1
            gereken = _kelime(d["line"]) / KONUSMA_HIZI
            if sh["duration_s"] + 0.5 < gereken:
                hatalar.append(f"shot {no}: {sh['duration_s']:g} sn, replik için en az {gereken:.1f} sn gerekli")
            if sh["lip_sync"] and d["speaker"] not in sh["characters"]:
                hatalar.append(f"shot {no}: lip_sync açık ama konuşan '{d['speaker']}' kadrajda değil")
            kaynak = next((diyaloglar[n].get("ses_kaynagi", "ekranda") for n in eslesen), "ekranda")
            if sh["lip_sync"] and kaynak != "ekranda":
                hatalar.append(f"shot {no}: replik '{kaynak}' ama lip_sync açık")
            if sh["lip_sync"] and sh["size"] in GENIS_KADRAJ:
                uyarilar.append(f"shot {no}: lip_sync açık ama kadraj geniş ({sh['size']})")
            if not sh["lip_sync"] and kaynak == "ekranda" and d["speaker"] in sh["characters"]:
                uyarilar.append(f"shot {no}: konuşan kadrajda ama lip_sync kapalı")
        elif sh["lip_sync"]:
            hatalar.append(f"shot {no}: diyalog yok ama lip_sync açık")

        if sh["duration_s"] > azami_plan_sn:
            uyarilar.append(f"shot {no}: {sh['duration_s']:g} sn, azami {azami_plan_sn:g} sn; bölünmeli")
        terim = KAMERA_TERIMI.search(sh["action"])
        if terim:
            uyarilar.append(f"shot {no}: action içinde kamera terimi '{terim.group(0)}'")
        for alan in ("action", "lighting", "audio"):
            if TURKCE_HARF.search(sh[alan]):
                uyarilar.append(f"shot {no}: {alan} Türkçe görünüyor; video modeli için İngilizce olmalı")

    for n in sorted(icerik - kapsanan):
        hatalar.append(f"senaryo satırı {n} hiçbir planda yok")
    for n in sorted(diyaloglar):
        sayi = replik_sayaci.get(n, 0)
        if sayi == 0:
            hatalar.append(f"diyalog satırı {n} hiçbir planın dialogue alanında yok")
        elif sayi > 1:
            hatalar.append(f"diyalog satırı {n} {sayi} planda tekrarlanıyor")

    toplam = sum(sh["duration_s"] for sh in shots)
    hedef = sahne["toplam_sure_sn"]
    sapma = abs(toplam - hedef) / hedef
    if sapma > SURE_TOLERANSI:
        hatalar.append(f"plan süreleri toplamı {toplam:g} sn, senaryo {hedef:g} sn (sapma %{sapma * 100:.0f})")

    boyutlar = [sh["size"] for sh in shots]
    for i in range(len(boyutlar) - 2):
        if boyutlar[i] == boyutlar[i + 1] == boyutlar[i + 2]:
            uyarilar.append(f"shot {i + 1}-{i + 3}: üç plan üst üste '{boyutlar[i]}'")
    return hatalar, uyarilar


# ---------------------------------------------------------------- 3) video için hazırla

def video_hazirla(cevap: dict, tur_ayarlari: dict | None = None) -> dict:
    """Her plana video_prompt ve sahne içi zaman çizelgesi ekler."""
    t = _tur_sahnesi(tur_ayarlari, cevap["sahne_id"])
    # uslup_eki kamera tarifini içermez; planın kendi movement'ı geçerli olur.
    uslup = (t.get("uslup_eki") or t["video_prompt_eki"]) if t else ""
    zaman = 0.0
    shots = []
    for sh in cevap["shots"]:
        kamera = f"{sh['size']}, {sh['angle']}, {sh['movement']}"
        parcalar = [p for p in (uslup, kamera, sh["action"], sh["lighting"], "vertical 9:16, no on-screen text") if p]
        yeni = dict(sh)
        yeni["video_prompt"] = ". ".join(parcalar)
        yeni["start_s"] = round(zaman, 2)
        zaman += sh["duration_s"]
        yeni["end_s"] = round(zaman, 2)
        yeni["lora"] = t["lora"] if t else []
        shots.append(yeni)
    return {**{k: cevap[k] for k in ("schema_version", "dizi_id", "bolum_no", "sahne_id")}, "shots": shots}


def birlestir(plan: dict, sahne_shotlari: list[dict]) -> dict:
    """Bölüm sırasına göre birleştirir; mevcut bolum1.json formatı (ep, title, shots)."""
    sira = {s["sahne_id"]: i for i, s in enumerate(plan["sahneler"])}
    eksik = [s["sahne_id"] for s in sahne_shotlari if s["sahne_id"] not in sira]
    if eksik:
        raise ValueError(f"planda olmayan sahne: {', '.join(eksik)}")
    shots, zaman, no = [], 0.0, 1
    for blok in sorted(sahne_shotlari, key=lambda b: sira[b["sahne_id"]]):
        for sh in blok["shots"]:
            yeni = dict(sh)
            yeni["sahne_ici_shot"] = sh["shot"]
            yeni["shot"] = no
            yeni["start_s"] = round(zaman, 2)
            zaman += sh["duration_s"]
            yeni["end_s"] = round(zaman, 2)
            # kurgu.py altyazı zamanlarını orig_start_s/orig_end_s'den okur; burada planlanan zaman çizelgesi.
            yeni["orig_start_s"], yeni["orig_end_s"] = yeni["start_s"], yeni["end_s"]
            shots.append(yeni)
            no += 1
    return {"ep": plan["bolum_no"], "title": plan["bolum_basligi"], "dizi_id": plan["dizi_id"], "shots": shots}


# ---------------------------------------------------------------- CLI

def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Shot list modülü")
    alt = ap.add_subparsers(dest="komut", required=True)
    p1 = alt.add_parser("prompt")
    p1.add_argument("sahne", type=Path)
    p1.add_argument("--tur", type=Path)
    p2 = alt.add_parser("isle")
    p2.add_argument("cevap", type=Path)
    p2.add_argument("sahne", type=Path)
    p2.add_argument("--tur", type=Path)
    p2.add_argument("--cikti", type=Path)
    p3 = alt.add_parser("birlestir")
    p3.add_argument("plan", type=Path)
    p3.add_argument("shotlar", type=Path, nargs="+")
    p3.add_argument("--cikti", type=Path, required=True)
    args = ap.parse_args(argv)

    oku = lambda p: json.loads(_oku(p)) if p else None
    try:
        if args.komut == "prompt":
            m = prompt_olustur(oku(args.sahne), oku(args.tur))
            print("===== SYSTEM =====\n" + m["system"] + "\n===== USER =====\n" + m["user"])
            return 0
        if args.komut == "birlestir":
            bolum = birlestir(oku(args.plan), [oku(p) for p in args.shotlar])
            args.cikti.write_text(json.dumps(bolum, ensure_ascii=False, indent=2), encoding="utf-8")
            print(f"{len(bolum['shots'])} plan, {bolum['shots'][-1]['end_s']:g} sn -> {args.cikti}")
            return 0
        cevap, sahne, tur = oku(args.cevap), oku(args.sahne), oku(args.tur)
    except (OSError, json.JSONDecodeError, ValueError) as e:
        print(f"hata: {e}", file=sys.stderr)
        return 2

    hatalar, uyarilar = dogrula_shot(cevap, sahne)
    for x in hatalar:
        print(f"HATA   {x}")
    for x in uyarilar:
        print(f"UYARI  {x}")
    if hatalar:
        print(f"\n{len(hatalar)} hata -> REDDEDİLDİ")
        return 1
    hazir = video_hazirla(cevap, tur)
    for sh in hazir["shots"]:
        d = f" | {sh['dialogue']['speaker']}: \"{sh['dialogue']['line']}\"" if sh["dialogue"] else ""
        print(f"{sh['shot']:>2}. {sh['start_s']:>5.1f}-{sh['end_s']:<5.1f} {sh['size']:<17} {sh['movement']:<13}"
              f"{' LS' if sh['lip_sync'] else '   '}{d}")
    if args.cikti:
        args.cikti.write_text(json.dumps(hazir, ensure_ascii=False, indent=2), encoding="utf-8")
        print(f"\nyazıldı: {args.cikti}")
    print(f"\n0 hata, {len(uyarilar)} uyarı -> GEÇTİ")
    return 0


if __name__ == "__main__":
    sys.exit(main())
