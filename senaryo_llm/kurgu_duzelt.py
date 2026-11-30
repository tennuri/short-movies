"""2. jüri reddinden sonra GPU'suz düzeltme: jüri notlarından kurgu kararı (EDL) üretip shot listesine uygular.

Kurgu karar listesi yalnızca var olan klipler üzerinde çalışır:
    {"kesimler": [{"shot": 2, "islem": "cikar"},
                  {"shot": 1, "islem": "kirp", "bas_s": 0.0, "sure_s": 0.8}],
     "gerekce": "..."}
`kirp`: klibin bas_s saniyesinden başlayıp sure_s kadarı kullanılır. Yeni plan ekleme, yeniden üretim gibi
GPU isteyen öneriler bu adımın kapsamı dışındadır (karar dosyasında `kapsam_disi` olarak not edilir).

    python kurgu_duzelt.py b01/bolum_shots.json b01/juri2.json --klipler b01/klipler --cikti b01/kurgu_karari.json
"""
from __future__ import annotations

import argparse
import json
import subprocess
import sys
from pathlib import Path

SISTEM = """Sen dikey kısa dizi (Reels/TikTok) kurgucususun. Elinde üretilmiş klipler ve 2. jürinin ret notları var.
Yeni görüntü üretemezsin; yalnızca planları ÇIKARABİLİR ya da KIRPABİLİRSİN (klibin bir bölümünü kullanmak).
Amaç jürinin kurgu sorunlarını çözmek: ilk 3 sn'de merak/çatışma, ilk replik en geç ~3 sn'de, tekrar eden
bilgi taşımayan planlar çıkarılsın, sonda tekrarlayan tereddüt tek plana insin. Sabit süre hedefi yok: detaylı anlatımı ve
sahnelerin duygusal adımlarını koru, yalnızca tekrarı ve ölü anı kes.
Kurallar:
- Diyaloglu planı çıkarma (hikâye bilgisi taşır); jüri açıkça çıkarılmasını istemedikçe.
- Diyaloglu planı kırparsan sure_s >= max(1.0, kelime_sayisi*0.4) olsun ve bas_s 0 kalsın (ses klibin başında).
- sure_s en az 0.6 sn; bas_s + sure_s klibin süresini aşamaz.
- Planların sırası değişmez.
Yalnızca JSON döndür:
{"kesimler": [{"shot": <no>, "islem": "cikar"|"kirp", "bas_s": <sn, kirp için>, "sure_s": <sn, kirp için>}],
 "kapsam_disi": ["GPU/yeniden üretim gerektiren öneriler, kısa"],
 "gerekce": "kısa açıklama"}"""


def klip_suresi(yol: Path) -> float | None:
    if not yol.exists():
        return None
    r = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", str(yol)],
                       capture_output=True, text=True)
    try:
        return float(r.stdout.strip())
    except ValueError:
        return None


def _sure(s: dict) -> float:
    return round(s["end_s"] - s["start_s"], 3) if "start_s" in s else float(s["duration_s"])


def _metin(s: dict) -> str:
    return ((s.get("dialogue") or {}).get("line") or "").strip()


def kullanici_mesaji(bolum: dict, juri: dict, klip_sureleri: dict[int, float | None]) -> str:
    satirlar = []
    for s in bolum["shots"]:
        d = s.get("dialogue") or {}
        satirlar.append({"shot": s["shot"], "sahne": s.get("scene"), "plan_s": _sure(s),
                         "klip_s": klip_sureleri.get(s["shot"]), "konusan": d.get("speaker"), "replik": d.get("line"),
                         "dis_ses": s.get("voiceover"), "eylem": s["action"][:140]})
    jur = {k: juri.get(k) for k in ("puanlar", "genel", "sorunlar", "notlar")}
    return (f"Bölüm: {bolum.get('title', '')} — şu an {sum(_sure(s) for s in bolum['shots']):.1f} sn, "
            f"{len(bolum['shots'])} plan.\n\nPLANLAR:\n{json.dumps(satirlar, ensure_ascii=False, indent=0)}\n\n"
            f"2. JÜRİ:\n{json.dumps(jur, ensure_ascii=False, indent=1)}")


def dogrula(karar: dict, bolum: dict, klip_sureleri: dict[int, float | None]) -> list[str]:
    hatalar = []
    shots = {s["shot"]: s for s in bolum["shots"]}
    gorulen = set()
    for k in karar.get("kesimler", []):
        n = k.get("shot")
        if n not in shots:
            hatalar.append(f"shot {n} yok")
            continue
        if n in gorulen:
            hatalar.append(f"shot {n} iki kez")
        gorulen.add(n)
        s = shots[n]
        if k.get("islem") == "cikar":
            continue
        if k.get("islem") != "kirp":
            hatalar.append(f"shot {n}: islem '{k.get('islem')}' geçersiz")
            continue
        bas, sure = float(k.get("bas_s", 0)), float(k.get("sure_s", 0))
        if sure < 0.6:
            hatalar.append(f"shot {n}: sure_s {sure} < 0.6")
        ks = klip_sureleri.get(n)
        if ks and bas + sure > ks + 0.05:
            hatalar.append(f"shot {n}: bas_s+sure_s {bas + sure:.2f} klip süresini ({ks:.2f}) aşıyor")
        if _metin(s):
            asgari = max(1.0, len(_metin(s).split()) * 0.4)
            if sure < asgari - 0.01:
                hatalar.append(f"shot {n}: diyaloglu, sure_s en az {asgari:.1f} olmalı")
            if bas > 0:
                hatalar.append(f"shot {n}: diyaloglu, bas_s 0 olmalı")
    toplam = uygula(bolum, karar, kontrolsuz=True)["toplam_s"]
    once = sum(_sure(s) for s in bolum["shots"])
    if toplam < 0.5 * once:
        hatalar.append(f"sonuç süresi {toplam:.1f} sn, öncekinin ({once:.1f}) yarısından az: anlatım kesilmemeli")
    return hatalar


def uygula(bolum: dict, karar: dict, kontrolsuz: bool = False) -> dict:
    """Kesimleri uygular; start_s/end_s yeniden hesaplanır, kırpılan planlara klip_bas_s yazılır."""
    kesim = {k["shot"]: k for k in karar.get("kesimler", []) if isinstance(k.get("shot"), int)}
    yeni, t = [], 0.0
    for s in bolum["shots"]:
        k = kesim.get(s["shot"])
        if k and k.get("islem") == "cikar":
            continue
        s = dict(s)
        d = _sure(s)
        if k and k.get("islem") == "kirp":
            d = float(k.get("sure_s", d))
            s["klip_bas_s"] = float(k.get("bas_s", 0))
        s["start_s"], s["end_s"], s["duration_s"] = round(t, 3), round(t + d, 3), round(d, 3)
        t += d
        yeni.append(s)
    return dict(bolum, shots=yeni, toplam_s=round(t, 3), kurgu_karari=None if kontrolsuz else karar)


def birlestir(onceki: dict, yeni: dict) -> dict:
    """Plan bazında: yeni kararın değindiği planlar öncekini ezer, değinmediği planlar önceki kesimini korur."""
    kesim = {k["shot"]: k for k in onceki.get("kesimler", [])}
    kesim.update({k["shot"]: k for k in yeni.get("kesimler", [])})
    return dict(yeni, kesimler=[kesim[n] for n in sorted(kesim)], onceki_kesim=len(onceki.get("kesimler", [])))


def karar_uret(bolum: dict, juri: dict, klipler: Path, saglayici: str = "deepseek") -> dict:
    from llm import sor_json

    sureler = {s["shot"]: klip_suresi(klipler / f"shot_{s['shot']:02d}.mp4") for s in bolum["shots"]}
    mesaj = kullanici_mesaji(bolum, juri, sureler)
    karar, _ = sor_json(SISTEM, mesaj, saglayici)
    hatalar = dogrula(karar, bolum, sureler)
    if hatalar:
        karar, _ = sor_json(SISTEM, mesaj + "\n\nÖnceki cevabın şu hataları vardı, düzelt:\n- " + "\n- ".join(hatalar),
                            saglayici)
        hatalar = dogrula(karar, bolum, sureler)
        if hatalar:
            raise ValueError("kurgu kararı geçersiz: " + "; ".join(hatalar))
    return karar


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="2. jüri notlarından kurgu kararı")
    ap.add_argument("shots", type=Path)
    ap.add_argument("juri", type=Path)
    ap.add_argument("--klipler", type=Path, required=True)
    ap.add_argument("--cikti", type=Path, required=True)
    ap.add_argument("--saglayici", default="deepseek")
    a = ap.parse_args(argv)
    oku = lambda p: json.loads(p.read_text(encoding="utf-8"))  # noqa: E731
    bolum = oku(a.shots)
    karar = karar_uret(bolum, oku(a.juri), a.klipler, a.saglayici)
    a.cikti.write_text(json.dumps(karar, ensure_ascii=False, indent=2), encoding="utf-8")
    yeni = uygula(bolum, karar)
    print(f"{len(bolum['shots'])} → {len(yeni['shots'])} plan, {yeni['toplam_s']} sn")
    return 0


if __name__ == "__main__":
    sys.exit(main())
