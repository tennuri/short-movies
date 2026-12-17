"""2. jüri: kurgulanmış bölümü hook, akıcılık, son ve (varsa) TRIBE v2 tepki eğrisiyle değerlendirir.

Girdi: kurgu.py çıktısı (mp4 + _kurgu.json) ve shot listesi. Üç kaynak birleşir:
  1. ölçümler : kesme ritmi, ilk sözün zamanı, sessizlik ve ses seviyesi (ffmpeg), eksik planlar
  2. TRIBE v2 : tribe_calistir.py'nin GPU'da çıkardığı tahmini nöral tepki eğrisi (isteğe bağlı)
  3. LLM      : hook kareleri + her planın orta karesi + zamanlı döküm -> puan ve zamanlı sorunlar

Karar "onay" ya da "ret"; ret'te sorunlar düzeltecek aşamaya göre gruplanır (video / lip_sync /
kurgu / shot_list / senaryo). Watcher bu listeyle ilgili aşamaları yeniden çalıştırır.

    python juri2.py animatik/animatik_b1.mp4 bolum1_shots.json
    python juri2.py bolum1.mp4 bolum1_shots.json --tribe bolum1_tribe.json --cikti bolum1_juri2.json
"""
from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
from pathlib import Path

from kurgu import altyazi_satirlari, sure

KLASOR = Path(__file__).parent
PROMPT = KLASOR / "juri2_prompt.md"
ASAMALAR = ("video", "lip_sync", "kurgu", "shot_list", "senaryo")
AGIRLIK = {"hook": 0.35, "akicilik": 0.3, "son": 0.15, "anlasilirlik": 0.1, "tribe": 0.1}
ESIK, HOOK_VETO = 7.0, 5.0


# ---------------------------------------------------------------- 1) ölçümler

def _ffmpeg_stderr(args: list[str]) -> str:
    return subprocess.run(["ffmpeg", "-nostdin", "-hide_banner", *args, "-f", "null", "-"],
                          capture_output=True, text=True).stderr


def ses_olcumleri(video: Path) -> dict:
    hata = _ffmpeg_stderr(["-i", str(video), "-af", "ebur128=framelog=quiet", "-vn"])
    lufs = re.findall(r"I:\s+(-?[\d.]+|-inf) LUFS", hata)
    sessiz = _ffmpeg_stderr(["-i", str(video), "-af", "silencedetect=noise=-45dB:d=1.5", "-vn"])
    baslar = [float(x) for x in re.findall(r"silence_start: (-?[\d.]+)", sessiz)]
    bitisler = [float(x) for x in re.findall(r"silence_end: ([\d.]+)", sessiz)]
    araliklar = [(round(max(0.0, b), 2), round(e, 2)) for b, e in zip(baslar, bitisler)]
    if len(baslar) > len(bitisler):  # sona kadar sessiz
        araliklar.append((round(max(0.0, baslar[-1]), 2), None))
    deger = lufs[-1] if lufs else None
    return {"lufs": None if deger in (None, "-inf") else float(deger), "sessizlikler": araliklar}


def olcumler(shots: list[dict], rapor: dict | None, ses: dict | None) -> dict:
    sureler = [sure(s) for s in shots]
    toplam = sum(sureler)
    satirlar = altyazi_satirlari(shots)
    kaynaklar = {x["shot"]: x["kaynak"] for x in (rapor or {}).get("shots", [])}
    o = {
        "toplam_s": round(toplam, 2), "plan_sayisi": len(shots),
        "ortalama_plan_s": round(toplam / max(1, len(shots)), 2), "en_uzun_plan_s": max(sureler, default=0),
        "kesme_10sn": round(len(shots) / max(toplam, 1e-6) * 10, 2),
        "ilk_soz_s": round(satirlar[0][0], 2) if satirlar else None,
        "ilk3sn_plan": sum(1 for s, t0 in zip(shots, _baslangiclar(sureler)) if t0 < 3.0),
        "uzun_planlar": [s["shot"] for s, d in zip(shots, sureler) if d > 5.0],
        "kaynaklar": kaynaklar,
        "animatik": any(k in ("previz", "kare", "bos") for k in kaynaklar.values()),
        "eksik_plan": [n for n, k in kaynaklar.items() if k == "bos"],
    }
    if ses:
        tamamen_sessiz = any(b <= 0.05 and (e is None or e >= toplam - 0.1) for b, e in ses["sessizlikler"])
        o["ses"] = {"lufs": ses["lufs"], "tamamen_sessiz": tamamen_sessiz,
                    "uzun_sessizlikler": [] if tamamen_sessiz else ses["sessizlikler"]}
    return o


def _baslangiclar(sureler: list[float]) -> list[float]:
    t, sonuc = 0.0, []
    for d in sureler:
        sonuc.append(t)
        t += d
    return sonuc


def kural_sorunlari(o: dict, shots: list[dict], rapor: dict | None = None) -> list[dict]:
    """LLM'e sormadan bilinen sorunlar."""
    bas = dict(zip([s["shot"] for s in shots], _baslangiclar([sure(s) for s in shots])))
    sorunlar = []
    # Multishot klibinde planlanan kesmeler yok (kurgu.multishot_uygula): planlar ekranda görünmüyor, altyazı yanlış
    # görüntünün üstünde. Kare örnekleri bunu jüriye göstermiyordu (Kaşağı b01: 12 grup, jüri anlaşılırlığa 8 verdi).
    sikisik = [x for x in (rapor or {}).get("shots", []) if x.get("sikisik")]
    for dosya in dict.fromkeys(x.get("dosya") for x in sikisik):
        grup = [x for x in sikisik if x.get("dosya") == dosya]
        sorunlar.append({"bas_s": grup[0]["bas_s"], "son_s": grup[-1]["son_s"], "shots": [x["shot"] for x in grup],
                         "asama": "video", "ciddiyet": "yuksek",
                         "sorun": f"planlar {[x['shot'] for x in grup]} tek klipte ama klipte planlanan kesmeler yok: "
                                  "model planları tek plana sıkıştırmış, bazı olaylar hiç görünmüyor",
                         "oneri": "grubu tek planlık kliplere bölerek yeniden üret", "kaynak": "kural"})
    for n in o["eksik_plan"]:
        s = next(x for x in shots if x["shot"] == n)
        sorunlar.append({"bas_s": bas[n], "son_s": bas[n] + sure(s), "shots": [n], "asama": "video",
                         "ciddiyet": "yuksek", "sorun": "plan için klip, kare ya da previz yok", "oneri": "planı üret",
                         "kaynak": "kural"})
    if o.get("ses") and not o["ses"]["tamamen_sessiz"] and o["ses"]["lufs"] is not None:
        if not -18 <= o["ses"]["lufs"] <= -10:
            sorunlar.append({"bas_s": 0, "son_s": o["toplam_s"], "shots": [], "asama": "kurgu", "ciddiyet": "orta",
                             "sorun": f"ses seviyesi {o['ses']['lufs']} LUFS (kısa video hedefi ≈ -14)",
                             "oneri": "loudnorm=I=-14 ile normalize et", "kaynak": "kural"})
    return sorunlar


# ---------------------------------------------------------------- 2) TRIBE v2

def tribe_ozet(tribe: dict, shots: list[dict]) -> dict:
    zaman, z = tribe["zaman_s"], tribe["aktivasyon_z"]
    tr = tribe.get("tr_s") or ((zaman[1] - zaman[0]) if len(zaman) > 1 else 1.0)
    sureler = [sure(s) for s in shots]
    plan = []
    for s, t0, d in zip(shots, _baslangiclar(sureler), sureler):
        degerler = [v for t, v in zip(zaman, z) if t0 <= t < t0 + d]
        plan.append({"shot": s["shot"], "bas_s": round(t0, 3), "son_s": round(t0 + d, 3),
                     "ort_z": round(sum(degerler) / len(degerler), 3) if degerler else None})
    hook = [v for t, v in zip(zaman, z) if t < 3.0]
    dususler, bas = [], None
    for t, v in list(zip(zaman, z)) + [(zaman[-1] + tr if zaman else 0, 0.0)]:
        if v < -0.8 and bas is None:
            bas = t
        elif v >= -0.8 and bas is not None:
            if t - bas >= 2.0:
                dususler.append((round(bas, 2), round(t, 2)))
            bas = None
    hook_z = sum(hook) / len(hook) if hook else 0.0
    return {"tr_s": tr, "hook_z": round(hook_z, 3), "puan": round(max(0.0, min(10.0, 6 + 2.5 * hook_z)), 2),
            "planlar": plan, "dususler": dususler}


# ---------------------------------------------------------------- 3) LLM

def kare_al(video: Path, t: float, hedef: Path) -> Path:
    subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-y", "-ss", f"{t:.2f}", "-i", str(video), "-frames:v", "1",
                    "-vf", "scale=360:-2", str(hedef)], check=True)
    return hedef


def kareleri_sec(video: Path, shots: list[dict], klasor: Path) -> list[tuple[float, str, Path]]:
    klasor.mkdir(parents=True, exist_ok=True)
    secim = [(t, f"hook {t:.1f} sn") for t in (0.0, 0.75, 1.5, 2.5)]
    for s, t0 in zip(shots, _baslangiclar([sure(x) for x in shots])):
        orta = t0 + sure(s) / 2
        if orta > 3.0:
            secim.append((orta, f"shot {s['shot']} ortası {orta:.1f} sn"))
    secim = secim[:16]
    return [(t, ad, kare_al(video, t, klasor / f"k{i:02d}.png")) for i, (t, ad) in enumerate(secim)]


def kullanici_metni(shots: list[dict], o: dict, tribe: dict | None, kareler: list) -> str:
    satir = ["# Bölüm planları (zaman, plan, kaynak)"]
    for s, t0 in zip(shots, _baslangiclar([sure(x) for x in shots])):
        d = s.get("dialogue") or {}
        konusma = f' | {d.get("speaker")}: "{d.get("line")}"' if d.get("line") else ""
        dis = f' | dış ses: "{s["voiceover"]}"' if s.get("voiceover") else ""
        satir.append(f"{t0:5.1f}-{t0 + sure(s):5.1f} sn  shot {s['shot']} [{o['kaynaklar'].get(s['shot'], '?')}] "
                     f"{s.get('size')}, {s.get('movement')}: {s.get('action')}{konusma}{dis}")
    satir += ["", "# Ölçümler", json.dumps({k: v for k, v in o.items() if k != "kaynaklar"}, ensure_ascii=False)]
    if tribe:
        satir += ["", "# TRIBE v2 (tahmini nöral tepki, bölüm içi z-puanı; düşüş = dikkat kaybı adayı)",
                  json.dumps({k: tribe[k] for k in ("hook_z", "dususler", "planlar")}, ensure_ascii=False)]
    satir += ["", "# Kareler (sırayla ekli)", *[f"{i + 1}. {ad}" for i, (_, ad, _) in enumerate(kareler)],
              "", "Bölümü değerlendir. Yalnızca JSON döndür."]
    return "\n".join(satir)


def llm_dogrula(c: dict, shot_nolari: set[int]) -> list[str]:
    hatalar = []
    for k in ("hook", "akicilik", "son", "anlasilirlik"):
        if not isinstance(c.get(k), (int, float)) or not 0 <= c[k] <= 10:
            hatalar.append(f"{k} 0-10 arası sayı olmalı")
    for i, s in enumerate(c.get("sorunlar", [])):
        if s.get("asama") not in ASAMALAR:
            hatalar.append(f"sorunlar[{i}].asama '{s.get('asama')}' geçersiz")
        if s.get("ciddiyet") not in ("yuksek", "orta", "dusuk"):
            hatalar.append(f"sorunlar[{i}].ciddiyet geçersiz")
        if set(s.get("shots", [])) - shot_nolari:
            hatalar.append(f"sorunlar[{i}] olmayan shot'a işaret ediyor: {sorted(set(s['shots']) - shot_nolari)}")
    po = c.get("puan_onerileri", {})
    if not isinstance(po, dict) or any(not isinstance(v, str) for v in po.values()):
        hatalar.append("puan_onerileri {hook, akicilik, son, anlasilirlik: metin} nesnesi olmalı")
    return hatalar


def llm_juri(system: str, user: str, gorseller: list[Path], shot_nolari: set[int], saglayici: str) -> tuple[dict, dict]:
    from llm import sor_json

    cevap, bilgi = sor_json(system, user, saglayici, gorseller=gorseller)
    hatalar = llm_dogrula(cevap, shot_nolari)
    if hatalar:
        cevap, bilgi = sor_json(system, user + "\n\nÖnceki cevabın şu hataları vardı, düzelt:\n- " + "\n- ".join(hatalar),
                                saglayici, gorseller=gorseller)
        hatalar = llm_dogrula(cevap, shot_nolari)
        if hatalar:
            raise ValueError("jüri cevabı geçersiz: " + "; ".join(hatalar))
    return cevap, bilgi


def llm_juri_ortalama(system: str, user: str, gorseller: list[Path], shot_nolari: set[int], saglayici: str,
                      tekrar: int = 3) -> tuple[dict, dict]:
    """Tek LLM çağrısı turdan tura 0,5 puan oynuyor (değişmeyen klipler farklı puanlandı): `tekrar` çağrının puan
    ortalaması. Sorun yalnızca çoğunlukta (>= yarısından fazlası) geçiyorsa ciddiyetini korur, tek çağrıdakiler bir kademe iner."""
    cevaplar, bilgi = [], {}
    for _ in range(max(1, tekrar)):
        c, bilgi = llm_juri(system, user, gorseller, shot_nolari, saglayici)
        cevaplar.append(c)
    if len(cevaplar) == 1:
        return cevaplar[0], bilgi
    n = len(cevaplar)
    birlesik = dict(cevaplar[0])
    for k in ("hook", "akicilik", "son", "anlasilirlik"):
        birlesik[k] = round(sum(float(c[k]) for c in cevaplar) / n, 2)
    indir = {"yuksek": "orta", "orta": "dusuk", "dusuk": "dusuk"}
    gruplar: dict[tuple, list[dict]] = {}
    for c in cevaplar:
        for sr in c.get("sorunlar", []):
            gruplar.setdefault((sr["asama"], tuple(sorted(sr.get("shots", [])))), []).append(sr)
    sorunlar = []
    for liste in gruplar.values():
        sr = dict(max(liste, key=lambda x: ("dusuk", "orta", "yuksek").index(x["ciddiyet"])))
        if len(liste) * 2 <= n:
            sr["ciddiyet"] = indir[sr["ciddiyet"]]
        sorunlar.append(sr)
    birlesik["sorunlar"] = sorunlar
    po: dict[str, str] = {}
    for k in ("hook", "akicilik", "son", "anlasilirlik"):
        metinler = []
        for c in cevaplar:
            m = (c.get("puan_onerileri") or {}).get(k, "").strip()
            if m and m not in metinler:
                metinler.append(m)
        po[k] = " | ".join(metinler[:2])
    birlesik["puan_onerileri"] = po
    birlesik["notlar"] = f"{n} çağrının ortalaması. " + str(cevaplar[0].get("notlar", ""))
    return birlesik, dict(bilgi, tekrar=n)


# ---------------------------------------------------------------- karar

def karar(cevap: dict, tribe: dict | None, kural: list[dict]) -> dict:
    puanlar = {k: float(cevap[k]) for k in ("hook", "akicilik", "son", "anlasilirlik")}
    if tribe:
        puanlar["tribe"] = tribe["puan"]
    agirlik = {k: AGIRLIK[k] for k in puanlar}
    genel = sum(puanlar[k] * agirlik[k] for k in puanlar) / sum(agirlik.values())
    sorunlar = kural + [dict(s, kaynak="llm") for s in cevap.get("sorunlar", [])]
    if tribe:
        for b, e in tribe["dususler"]:
            etkilenen = [p["shot"] for p in tribe["planlar"] if p["bas_s"] < e and p["son_s"] > b]
            sorunlar.append({"bas_s": b, "son_s": e, "shots": etkilenen, "asama": "kurgu", "ciddiyet": "dusuk",
                             "sorun": "TRIBE v2 tahmini tepki düşüşü", "oneri": "bu aralığı kısalt ya da yeni bilgiyle aç",
                             "kaynak": "tribe"})
    nedenler = []
    if genel < ESIK:
        nedenler.append(f"genel puan {genel:.2f} < {ESIK}")
    if puanlar["hook"] < HOOK_VETO:
        nedenler.append(f"hook {puanlar['hook']} < {HOOK_VETO} (veto)")
    if any(s["ciddiyet"] == "yuksek" for s in sorunlar):
        nedenler.append("yüksek ciddiyetli sorun var")
    yeniden: dict[str, list[int]] = {}
    for s in sorunlar:
        if s["ciddiyet"] != "dusuk":
            yeniden.setdefault(s["asama"], [])
            yeniden[s["asama"]] = sorted(set(yeniden[s["asama"]]) | set(s.get("shots", [])))
    return {"karar": "ret" if nedenler else "onay", "genel": round(genel, 2), "puanlar": puanlar,
            "nedenler": nedenler, "yeniden": yeniden, "sorunlar": sorunlar, "notlar": cevap.get("notlar", ""),
            "puan_onerileri": {k: v for k, v in (cevap.get("puan_onerileri") or {}).items() if v}}


def degerlendir(video: Path, veri: dict, rapor: dict | None = None, tribe: dict | None = None,
                saglayici: str = "deepseek", hazir_cevap: dict | None = None, tekrar: int = 3) -> dict:
    shots = veri["shots"]
    o = olcumler(shots, rapor, ses_olcumleri(video))
    t_ozet = tribe_ozet(tribe, shots) if tribe else None
    kural = kural_sorunlari(o, shots, rapor)
    kareler = kareleri_sec(video, shots, video.with_name(video.stem + "_juri2_kareler"))
    user = kullanici_metni(shots, o, t_ozet, kareler)
    if hazir_cevap is None:
        cevap, bilgi = llm_juri_ortalama(PROMPT.read_text(encoding="utf-8"), user, [k for _, _, k in kareler],
                                         {s["shot"] for s in shots}, saglayici, tekrar)
    else:
        cevap, bilgi = hazir_cevap, {"saglayici": "hazir"}
        hatalar = llm_dogrula(cevap, {s["shot"] for s in shots})
        if hatalar:
            raise ValueError("; ".join(hatalar))
    sonuc = karar(cevap, t_ozet, kural)
    sonuc.update({"olcumler": o, "tribe": t_ozet, "model_bilgi": bilgi})
    return sonuc


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="2. jüri: hook, akıcılık, TRIBE v2")
    ap.add_argument("video", type=Path)
    ap.add_argument("shots", type=Path)
    ap.add_argument("--kurgu", type=Path, help="kurgu raporu (varsayılan <video>_kurgu.json)")
    ap.add_argument("--tribe", type=Path, help="tribe_calistir.py çıktısı")
    ap.add_argument("--saglayici", default="deepseek")
    ap.add_argument("--llm-cevap", type=Path, help="Modelin yerine hazır jüri cevabı (çevrimdışı test)")
    ap.add_argument("--cikti", type=Path)
    a = ap.parse_args(argv)
    oku = lambda p: json.loads(p.read_text(encoding="utf-8"))  # noqa: E731
    kurgu = a.kurgu or a.video.with_name(a.video.stem + "_kurgu.json")
    try:
        r = degerlendir(a.video, oku(a.shots), oku(kurgu) if kurgu.exists() else None,
                        oku(a.tribe) if a.tribe else None, a.saglayici, oku(a.llm_cevap) if a.llm_cevap else None)
    except Exception as e:
        print(f"DURDU: {type(e).__name__}: {e}", file=sys.stderr)
        return 2
    cikti = a.cikti or a.video.with_name(a.video.stem + "_juri2.json")
    cikti.write_text(json.dumps(r, ensure_ascii=False, indent=2), encoding="utf-8")
    p = r["puanlar"]
    print(f"[juri2] genel {r['genel']} | " + ", ".join(f"{k} {v}" for k, v in p.items()))
    for s in r["sorunlar"]:
        print(f"   {s['ciddiyet']:6s} {s['asama']:9s} {s['bas_s']:.1f}-{s['son_s'] if s['son_s'] is not None else '?'} sn "
              f"shots {s.get('shots')}: {s['sorun']}")
    for k, v in r.get("puan_onerileri", {}).items():
        print(f"   öneri [{k} {p.get(k)}]: {v}")
    print(f"KARAR: {r['karar'].upper()}" + (f" ({'; '.join(r['nedenler'])})" if r["nedenler"] else ""))
    if r["yeniden"]:
        print("yeniden: " + ", ".join(f"{k} -> {v}" for k, v in r["yeniden"].items()))
    print(f"-> {cikti}")
    return 0 if r["karar"] == "onay" else 1


if __name__ == "__main__":
    sys.exit(main())
