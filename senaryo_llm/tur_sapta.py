"""Tür modülü: sahne bazlı tür saptama ve üretim ayarına çevirme.

İki adım:
  1) prompt  : bölüm planı (+ varsa sahne senaryoları) -> sınıflandırıcı LLM'e mesajlar
  2) isle    : LLM cevabını doğrula, tur_profilleri.json ile harmanla -> üretim ayarları

Kullanım:
    python tur_sapta.py prompt plan.json --sahneler cikti_S03.json ornek_sahne_S02.json
    python tur_sapta.py isle plan.json cevap.json --cikti tur_ayarlari.json

Pipeline içinden:
    from tur_sapta import prompt_olustur, dogrula_tur, ayarlari_uret

LoRA kütüphanesi ertelendi: ayarlarda 'lora' boş gelir, stil prompt tarifiyle çalışılır.
Çıkış kodu (isle): 0 geçti, 1 hata var, 2 dosya okunamadı.
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

import jsonschema

KLASOR = Path(__file__).parent
SEMA = KLASOR / "tur_saptama.schema.json"
SISTEM = KLASOR / "tur_sistem_prompt.md"
PROFILLER = KLASOR / "tur_profilleri.json"

TURLER = ["drama", "aksiyon", "gerilim", "komedi", "romantik", "korku", "gizem"]
UYUMSUZLUK_ESIGI = 1.0   # plan ipucu ile L1 farkı (0-2)
DUSUK_GUVEN = 0.5
SICRAMA_GUVEN = 0.6


def _oku(yol: Path) -> str:
    return yol.read_text(encoding="utf-8")


def _l1(a: dict, b: dict) -> float:
    return sum(abs(a.get(k, 0) - b.get(k, 0)) for k in set(a) | set(b))


def _baskin(karisim: dict) -> str:
    return max(karisim.items(), key=lambda kv: kv[1])[0]


def _yuzde(karisim: dict) -> str:
    return ", ".join(f"{k} %{v * 100:.0f}" for k, v in sorted(karisim.items(), key=lambda kv: -kv[1]))


def profilleri_yukle(yol: Path = PROFILLER) -> dict:
    p = json.loads(_oku(yol))
    eksik = [t for t in TURLER if t not in p["turler"]]
    if eksik:
        raise ValueError(f"tur_profilleri.json'da eksik tür: {', '.join(eksik)}")
    for t, prof in p["turler"].items():
        for juri in ("juri1", "juri2"):
            top = sum(prof[juri].values())
            if abs(top - 1) > 0.01:
                raise ValueError(f"{t}.{juri} ağırlıkları toplamı {top:.2f}, 1.0 olmalı")
    return p


# ---------------------------------------------------------------- 1) prompt

def _plan_ipucu(plan: dict, plan_sahne: dict) -> tuple[dict, str]:
    if plan_sahne.get("tur_etiketi"):
        return plan_sahne["tur_etiketi"], "sahne"
    return plan["tur_karisimi"], "bölüm geneli"


def _senaryo_ozeti(sahne: dict) -> str:
    satirlar = []
    for s in sahne["satirlar"]:
        if s["tip"] == "aksiyon":
            satirlar.append(f"  - (aksiyon) {s['metin']}")
        elif s["tip"] == "diyalog":
            satirlar.append(f"  - {s['karakter_id']} [{s['ton']}]: \"{s['replik']}\"")
    return "\n".join(satirlar)


def prompt_olustur(plan: dict, sahne_senaryolari: dict[str, dict] | None = None) -> dict[str, str]:
    sahne_senaryolari = sahne_senaryolari or {}
    sistem = _oku(SISTEM).replace("{{SEMA}}", _oku(SEMA).strip())

    parcalar = [
        f"# Bölüm: {plan['dizi_id']} / {plan['bolum_no']} — \"{plan['bolum_basligi']}\"",
        f"Format: {plan['format']}. Logline: {plan['logline']}",
        "",
    ]
    for s in plan["sahneler"]:
        ipucu, kaynak = _plan_ipucu(plan, s)
        parcalar += [
            f"## {s['sahne_id']} — {s['ic_dis']} {s['mekan_id']}, {s['zaman']}, {s.get('zaman_akisi', 'normal')}",
            f"Özet: {s['ozet']}",
            f"Amaç: {s['amac']}",
            f"Duygu: {s['duygu']['baslangic']} → {s['duygu']['bitis']}",
            f"Plan ipucu ({kaynak}): {_yuzde(ipucu)}",
        ]
        if s["sahne_id"] in sahne_senaryolari:
            parcalar += ["Senaryo:", _senaryo_ozeti(sahne_senaryolari[s["sahne_id"]])]
        else:
            parcalar.append("Senaryo: henüz yazılmadı; plana göre karar ver ve güveni buna göre düşür.")
        parcalar.append("")
    parcalar.append(
        f"Bu {len(plan['sahneler'])} sahnenin hepsi için tür saptamasını yap. "
        f"dizi_id \"{plan['dizi_id']}\", bolum_no {plan['bolum_no']}. Yalnızca JSON döndür."
    )
    return {"system": sistem.strip() + "\n", "user": "\n".join(parcalar)}


# ---------------------------------------------------------------- 2) doğrula

def dogrula_tur(cevap: dict, plan: dict) -> tuple[list[str], list[str]]:
    hatalar: list[str] = []
    uyarilar: list[str] = []

    sema = json.loads(_oku(SEMA))
    sema_hatalari = sorted(jsonschema.Draft202012Validator(sema).iter_errors(cevap),
                           key=lambda e: list(map(str, e.path)))
    for e in sema_hatalari:
        hatalar.append(f"şema: {'/'.join(map(str, e.path)) or '(kök)'}: {e.message}")
    if sema_hatalari:
        return hatalar, uyarilar

    if cevap["dizi_id"] != plan["dizi_id"] or cevap["bolum_no"] != plan["bolum_no"]:
        hatalar.append("dizi_id/bolum_no bölüm planıyla eşleşmiyor")

    plan_idler = [s["sahne_id"] for s in plan["sahneler"]]
    cevap_idler = [s["sahne_id"] for s in cevap["sahneler"]]
    for sid in sorted(set(plan_idler) - set(cevap_idler)):
        hatalar.append(f"{sid} planda var ama cevapta yok")
    for sid in sorted(set(cevap_idler) - set(plan_idler)):
        hatalar.append(f"{sid} cevapta var ama planda yok")
    tekrar = sorted({x for x in cevap_idler if cevap_idler.count(x) > 1})
    if tekrar:
        hatalar.append(f"tekrarlanan sahne: {', '.join(tekrar)}")
    if not hatalar and cevap_idler != plan_idler:
        uyarilar.append("sahne sırası plandan farklı")

    plan_haritasi = {s["sahne_id"]: s for s in plan["sahneler"]}
    onceki = None
    for s in cevap["sahneler"]:
        sid, k = s["sahne_id"], s["tur_karisimi"]
        top = sum(k.values())
        if abs(top - 1) > 0.05:
            hatalar.append(f"{sid}: tür karışımı toplamı {top:.2f}, 1.0 olmalı")
        for t, v in k.items():
            if v < 0.1:
                uyarilar.append(f"{sid}: {t} oranı {v:.2f} çok küçük; çıkarılmalı")
        if k.get("aksiyon", 0) >= 0.5 and s["enerji"] < 0.3:
            uyarilar.append(f"{sid}: aksiyon baskın ama enerji {s['enerji']:.2f}")
        if s["enerji"] > 0.8 and k.get("aksiyon", 0) + k.get("gerilim", 0) + k.get("korku", 0) < 0.3:
            uyarilar.append(f"{sid}: enerji {s['enerji']:.2f} yüksek ama tür buna uymuyor")
        if s["guven"] < DUSUK_GUVEN:
            uyarilar.append(f"{sid}: düşük güven ({s['guven']:.2f}) → insana göster")
        if sid in plan_haritasi:
            ipucu, kaynak = _plan_ipucu(plan, plan_haritasi[sid])
            fark = _l1(k, ipucu)
            if fark > UYUMSUZLUK_ESIGI:
                uyarilar.append(f"{sid}: plan ipucuyla ({kaynak}) büyük fark, L1={fark:.2f} → watcher'a")
        if onceki and _baskin(onceki["tur_karisimi"]) != _baskin(k) \
                and onceki["guven"] < SICRAMA_GUVEN and s["guven"] < SICRAMA_GUVEN:
            uyarilar.append(
                f"{onceki['sahne_id']}→{sid}: baskın tür {_baskin(onceki['tur_karisimi'])}→{_baskin(k)} "
                "düşük güvenle sıçrıyor"
            )
        onceki = s
    return hatalar, uyarilar


# ---------------------------------------------------------------- 3) harmanla

def _harmanla_sozluk(karisim: dict, profiller: dict, anahtar: str) -> dict:
    sonuc: dict[str, float] = {}
    for tur, oran in karisim.items():
        for k, v in profiller["turler"][tur][anahtar].items():
            sonuc[k] = sonuc.get(k, 0) + oran * v
    top = sum(sonuc.values())
    return {k: round(v / top, 2) for k, v in sonuc.items()}


def ayarlari_uret(cevap: dict, plan: dict, profiller: dict) -> dict:
    """Doğrulanmış cevabı üretim ayarına çevirir. Önce dogrula_tur çağrılmış olmalı."""
    h = profiller["harman"]
    _, uyarilar = dogrula_tur(cevap, plan)
    sahneler = []
    for s in cevap["sahneler"]:
        top = sum(s["tur_karisimi"].values())
        karisim = {t: v / top for t, v in s["tur_karisimi"].items()}
        sirali = sorted(karisim.items(), key=lambda kv: -kv[1])
        prompt_turleri = [t for t, v in sirali if v >= h["prompt_icin_min_oran"]][: h["prompt_icin_max_tur"]]
        parcalar = [profiller["turler"][t]["stil"] for t in prompt_turleri] + [
            profiller["kamera_tarifleri"][s["kamera"]],
            profiller["isik_tarifleri"][s["isik"]],
            profiller["tempo_tarifleri"][s["tempo"]],
        ]
        lora = [l for t in prompt_turleri for l in profiller["turler"][t]["lora"]][: h["max_lora"]]
        sahneler.append({
            "sahne_id": s["sahne_id"],
            "baskin_tur": sirali[0][0],
            "tur_karisimi": {t: round(v, 2) for t, v in sirali},
            # Stil ve ışık tarifleri aynı ifadeyi içerebilir ("deep shadows"); sırayı koruyarak tekilleştir.
            "video_prompt_eki": ", ".join(dict.fromkeys(x.strip() for p in parcalar for x in p.split(","))),
            # Kamera tarifi olmadan: shot list her plana kendi kamera hareketini koyar, çelişmesin.
            "uslup_eki": ", ".join(dict.fromkeys(
                x.strip() for p in parcalar if p != profiller["kamera_tarifleri"][s["kamera"]]
                for x in p.split(",")
            )),
            "lora": lora,
            "lora_durumu": "ertelendi" if not lora else "aktif",
            "karakter_lora_min_agirlik": h["karakter_lora_min_agirlik"],
            "enerji": s["enerji"],
            "juri1_agirliklari": _harmanla_sozluk(karisim, profiller, "juri1"),
            "juri2_agirliklari": _harmanla_sozluk(karisim, profiller, "juri2"),
            "muzik_paleti": [profiller["turler"][t]["muzik"] for t in prompt_turleri],
            "sfx_yogunlugu": round(sum(v * profiller["turler"][t]["sfx_yogunlugu"] for t, v in karisim.items()), 2),
            "guven": s["guven"],
            "watcher_notlari": [u for u in uyarilar if u.startswith(s["sahne_id"])],
        })
    return {"dizi_id": cevap["dizi_id"], "bolum_no": cevap["bolum_no"], "kaynak": "tur_sapta", "sahneler": sahneler}


# ---------------------------------------------------------------- CLI

def _sahne_dosyalari(yollar: list[Path]) -> dict[str, dict]:
    sonuc = {}
    for y in yollar:
        d = json.loads(_oku(y))
        sonuc[d["sahne_id"]] = d
    return sonuc


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Tür modülü")
    alt = ap.add_subparsers(dest="komut", required=True)
    p1 = alt.add_parser("prompt", help="Sınıflandırıcı mesajlarını yazdır")
    p1.add_argument("plan", type=Path)
    p1.add_argument("--sahneler", type=Path, nargs="*", default=[], help="Screenplay sahne JSON'ları")
    p1.add_argument("--json", action="store_true")
    p2 = alt.add_parser("isle", help="LLM cevabını doğrula ve üretim ayarına çevir")
    p2.add_argument("plan", type=Path)
    p2.add_argument("cevap", type=Path)
    p2.add_argument("--cikti", type=Path)
    args = ap.parse_args(argv)

    try:
        plan = json.loads(_oku(args.plan))
        if args.komut == "prompt":
            m = prompt_olustur(plan, _sahne_dosyalari(args.sahneler))
            print(json.dumps(m, ensure_ascii=False, indent=2) if args.json
                  else "===== SYSTEM =====\n" + m["system"] + "\n===== USER =====\n" + m["user"])
            return 0
        cevap = json.loads(_oku(args.cevap))
        profiller = profilleri_yukle()
    except (OSError, json.JSONDecodeError, ValueError) as e:
        print(f"dosya okunamadı: {e}", file=sys.stderr)
        return 2

    hatalar, uyarilar = dogrula_tur(cevap, plan)
    for x in hatalar:
        print(f"HATA   {x}")
    for x in uyarilar:
        print(f"UYARI  {x}")
    if hatalar:
        print(f"\n{len(hatalar)} hata -> REDDEDİLDİ (sınıflandırıcı yeniden çalıştırılmalı)")
        return 1

    ayarlar = ayarlari_uret(cevap, plan, profiller)
    for s in ayarlar["sahneler"]:
        print(f"\n{s['sahne_id']}  {s['baskin_tur']:<8} güven {s['guven']:.2f}  "
              f"karışım: {_yuzde(s['tur_karisimi'])}")
        print(f"  prompt eki : {s['video_prompt_eki']}")
        print(f"  1. jüri    : {s['juri1_agirliklari']}")
        print(f"  2. jüri    : {s['juri2_agirliklari']}")
        print(f"  müzik      : {' + '.join(s['muzik_paleti'])} | SFX {s['sfx_yogunlugu']} | LoRA {s['lora_durumu']}")
    if args.cikti:
        args.cikti.write_text(json.dumps(ayarlar, ensure_ascii=False, indent=2), encoding="utf-8")
        print(f"\nyazıldı: {args.cikti}")
    print(f"\n0 hata, {len(uyarilar)} uyarı -> GEÇTİ")
    return 0


if __name__ == "__main__":
    sys.exit(main())
