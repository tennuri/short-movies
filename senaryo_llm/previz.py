"""Previz: senaryo + shot listesinden Blender'da kaba sahne kurar ve previz jürisinden geçirir.

Video üretiminden önce, ucuza: karakterler sesiz, yüzsüz renkli mankenler.

Akış:
  1. blokla : Blocking LLM (Kimi) sahnenin 3B yerleşimini yazar -> doğrulanır
  2. kur    : Blender (CPU) seti, mankenleri ve her planın kamerasını kurar, render alır
  3. juri   : geometri kontrolleri (kodda) + görüntü okuyan LLM (Kimi) -> karar

    python previz.py hepsi ornek_sahne_S02.json shots_S02.json --cikti previz_S02
    python previz.py blokla sahne.json shots.json --cikti previz_S02
    python previz.py kur previz_S02/blocking.json shots.json --cikti previz_S02
    python previz.py juri previz_S02 shots.json

Karar: onay -> video üretimine geç; yeniden_blokla -> geri bildirimle 1. adıma dön.
"""
from __future__ import annotations

import argparse
import json
import math
import subprocess
import sys
from pathlib import Path

import jsonschema

KLASOR = Path(__file__).parent
SEMA = KLASOR / "previz_blocking.schema.json"
BLOK_PROMPT = KLASOR / "previz_blocking_prompt.md"
JURI_PROMPT = KLASOR / "previz_juri_prompt.md"
ESIK = 7.0
KONUM_SICRAMASI_M = 1.5


def _oku(y: Path) -> str:
    return y.read_text(encoding="utf-8")


def _json(y: Path) -> dict:
    return json.loads(_oku(y))


def _yaz(y: Path, veri) -> None:
    y.parent.mkdir(parents=True, exist_ok=True)
    y.write_text(json.dumps(veri, ensure_ascii=False, indent=2), encoding="utf-8")


# ---------------------------------------------------------------- 1) blocking

def blok_mesajlari(sahne: dict, shots: dict, geri_bildirim: list[str] | None = None,
                   onceki: dict | None = None) -> dict[str, str]:
    sistem = _oku(BLOK_PROMPT).replace("{{SEMA}}", _oku(SEMA).strip())
    b = sahne["baslik_satiri"]
    satirlar = [f"# Sahne {sahne['sahne_id']} — {b['ic_dis']} {b['mekan_id']}, {b['zaman']}", "", "## Senaryo", ""]
    for s in sahne["satirlar"]:
        if s["tip"] == "aksiyon":
            satirlar.append(f"{s['satir_no']}. (aksiyon) {s['metin']}")
        elif s["tip"] == "diyalog":
            satirlar.append(f"{s['satir_no']}. {s['karakter_id']} [{s['ton']}]: \"{s['replik']}\"")
    satirlar += ["", "## Shot listesi", ""]
    for sh in shots["shots"]:
        d = f" | konuşan: {sh['dialogue']['speaker']}" if sh.get("dialogue") else ""
        satirlar.append(f"shot {sh['shot']}: {sh['size']}, {sh['angle']}, {sh['movement']} | karakterler: "
                        f"{', '.join(sh['characters']) or '-'}{d} | {sh['action']}")
    if geri_bildirim:
        satirlar += ["", "## Önceki blocking'e jüri ve doğrulayıcı geri bildirimi (bunları düzelt)", ""]
        satirlar += [f"- {g}" for g in geri_bildirim]
        if onceki:
            satirlar += ["", "Önceki blocking:", json.dumps(onceki, ensure_ascii=False)]
    satirlar += ["", f"dizi_id \"{sahne['dizi_id']}\", bolum_no {sahne['bolum_no']}, sahne_id \"{sahne['sahne_id']}\". "
                     "Yalnızca JSON döndür."]
    return {"system": sistem, "user": "\n".join(satirlar)}


def onar_blocking(bl: dict, shots: dict) -> dict:
    """LLM'e gitmeden düzeltilebilen tutarlılık hataları: over-the-shoulder planında omuz_karakter yerleşimde yoksa,
    özne dışındaki ilk yerleşik karakter omuz olur (Kaşağı v3 S01 shot 15: ikinci tur 587 sn sürüp bu yüzden reddedildi)."""
    plan = {s["shot"]: s for s in shots.get("shots", [])}
    for b in bl.get("shots", []):
        if plan.get(b.get("shot"), {}).get("size") != "over-the-shoulder":
            continue
        yer = [y["karakter_id"] for y in b.get("yerlesim", [])]
        if b.get("omuz_karakter") not in yer:
            adaylar = [k for k in yer if k != b.get("ozne")] or yer
            if adaylar:
                b["omuz_karakter"] = adaylar[0]
    return bl


def dogrula_blocking(bl: dict, shots: dict) -> tuple[list[str], list[str]]:
    hatalar = [f"şema: {'/'.join(map(str, e.path)) or '(kök)'}: {e.message}"
               for e in jsonschema.Draft202012Validator(json.loads(_oku(SEMA))).iter_errors(bl)]
    if hatalar:
        return hatalar, []
    uyarilar: list[str] = []
    W, D = bl["set"]["genislik_m"] / 2, bl["set"]["derinlik_m"] / 2
    karakterler = {k["karakter_id"] for k in bl["karakterler"]}
    objeler = {o["id"] for o in bl["set"]["objeler"]}
    plan = {s["shot"]: s for s in shots["shots"]}
    bl_shot = {b["shot"]: b for b in bl["shots"]}
    for n in sorted(set(plan) - set(bl_shot)):
        hatalar.append(f"shot {n} blocking'de yok")
    for n in sorted(set(bl_shot) - set(plan)):
        hatalar.append(f"shot {n} shot listesinde yok")
    for n, b in sorted(bl_shot.items()):
        if n not in plan:
            continue
        yer = {y["karakter_id"] for y in b["yerlesim"]}
        for k in sorted(set(plan[n]["characters"]) - yer):
            hatalar.append(f"shot {n}: '{k}' shot listesinde var, yerleşimde yok")
        for k in sorted(yer - set(plan[n]["characters"])):
            uyarilar.append(f"shot {n}: '{k}' yerleşimde var ama shot listesinde yok")
        for k in sorted(yer - karakterler):
            hatalar.append(f"shot {n}: '{k}' karakterler listesinde tanımlı değil")
        if b["ozne"] not in yer and b["ozne"] not in objeler:
            hatalar.append(f"shot {n}: özne '{b['ozne']}' ne bu plandaki bir karakter ne bir obje")
        if plan[n]["size"] == "over-the-shoulder" and b.get("omuz_karakter") not in yer:
            hatalar.append(f"shot {n}: over-the-shoulder için omuz_karakter bu planda olmalı")
        for y in b["yerlesim"]:
            if abs(y["x"]) > W or abs(y["y"]) > D:
                hatalar.append(f"shot {n}: '{y['karakter_id']}' setin dışında ({y['x']}, {y['y']})")
    for o in bl["set"]["objeler"]:
        if abs(o["x"]) > W * 3 or abs(o["y"]) > D * 3:
            uyarilar.append(f"obje '{o['id']}' setten çok uzakta")
    return hatalar, uyarilar


def blokla(sahne: dict, shots: dict, cikti: Path, saglayici: str = "deepseek",
           geri_bildirim: list[str] | None = None, onceki: dict | None = None) -> dict:
    from llm import sor_json

    m = blok_mesajlari(sahne, shots, geri_bildirim, onceki)
    bl, bilgi = sor_json(m["system"], m["user"], saglayici)
    hatalar, uyarilar = dogrula_blocking(onar_blocking(bl, shots), shots)
    if hatalar:  # bir düzeltme turu
        m = blok_mesajlari(sahne, shots, (geri_bildirim or []) + hatalar, bl)
        bl, bilgi2 = sor_json(m["system"], m["user"], saglayici)
        bilgi["sure_sn"] += bilgi2["sure_sn"]
        hatalar, uyarilar = dogrula_blocking(onar_blocking(bl, shots), shots)
    _yaz(cikti / "blocking.json", bl)
    print(f"[blocking] {bilgi['sure_sn']} sn | {len(hatalar)} hata, {len(uyarilar)} uyarı")
    for x in hatalar:
        print(f"   HATA   {x}")
    for x in uyarilar:
        print(f"   UYARI  {x}")
    if hatalar:
        raise RuntimeError("blocking doğrulamadan geçmedi")
    return bl


# ---------------------------------------------------------------- 2) Blender

def kur(blocking_yolu: Path, shots_yolu: Path, cikti: Path, ornek: int = 16, derinlik: bool = False) -> dict:
    from yollar import blender

    komut = [str(blender()), "-b", "--factory-startup", "-P", str(KLASOR / "previz_blender.py"), "--",
             str(blocking_yolu.resolve()), str(shots_yolu.resolve()), str(cikti.resolve()), str(ornek)]
    if derinlik:  # derinlik rehber kareleri (cikti/derinlik/<sahne>_<shot>/%04d.png), normal previz karesi yok
        komut.append("--derinlik")
    s = subprocess.run(komut, capture_output=True, text=True, encoding="utf-8", errors="replace")
    (cikti / "blender_log.txt").write_text(s.stdout + "\n" + s.stderr, encoding="utf-8")
    if "PREVIZ_BITTI" not in s.stdout:
        son = "\n".join((s.stdout + s.stderr).strip().splitlines()[-15:])
        raise RuntimeError(f"Blender previz'i bitirmedi (kod {s.returncode}):\n{son}")
    meta = _json(cikti / "previz_meta.json")
    print(f"[blender] {len(meta['shots'])} plan render edildi -> {cikti}")
    return meta


# ---------------------------------------------------------------- 3) jüri

def _kadrajda(e: list[float]) -> bool:
    return e[2] > 0 and -0.02 <= e[0] <= 1.02 and -0.02 <= e[1] <= 1.02


def _kamera_tarafi(kam: list[float], a: dict, b: dict) -> int:
    """Kamera A->B çizgisinin solunda mı sağında mı (yukarıdan bakış, 2B çapraz çarpım)."""
    cx = (b["x"] - a["x"]) * (kam[1] - a["y"]) - (b["y"] - a["y"]) * (kam[0] - a["x"])
    return 1 if cx > 0 else -1


def geometri_juri(meta: dict, shots: dict, blocking: dict) -> dict[int, dict]:
    plan = {s["shot"]: s for s in shots["shots"]}
    ozne = {b["shot"]: b["ozne"] for b in blocking["shots"]}
    omuz = {b["shot"]: b.get("omuz_karakter") for b in blocking["shots"]}
    W, D = blocking["set"]["genislik_m"] / 2, blocking["set"]["derinlik_m"] / 2
    yerlesim = {b["shot"]: {y["karakter_id"]: y for y in b["yerlesim"]} for b in blocking["shots"]}
    sonuc = {s["shot"]: {"hatalar": [], "uyarilar": []} for s in meta["shots"]}
    onceki = None
    son_konum: dict[str, dict] = {}   # her karakterin en son görüldüğü yer (dinleyici kadrajda olmasa da)
    for k in meta["shots"]:
        n, sh, r = k["shot"], plan[k["shot"]], sonuc[k["shot"]]
        son_konum.update(yerlesim.get(n, {}))
        d = sh.get("dialogue")
        if d and d["speaker"] in yerlesim.get(n, {}):
            # Konuşan, en yakın diğer karaktere (bu planda ya da en son görüldüğü yerde) dönük olmalı.
            ko = yerlesim[n][d["speaker"]]
            digerleri = [v for kid, v in son_konum.items() if kid != d["speaker"]]
            if digerleri:
                dinleyen = min(digerleri, key=lambda v: (v["x"] - ko["x"]) ** 2 + (v["y"] - ko["y"]) ** 2)
                yon = math.degrees(math.atan2(dinleyen["x"] - ko["x"], dinleyen["y"] - ko["y"])) % 360
                fark = abs((ko["bakis_deg"] - yon + 180) % 360 - 180)
                if fark > 100:
                    r["uyarilar"].append(f"konuşan '{d['speaker']}' {dinleyen['karakter_id']}'e dönük değil "
                                         f"(bakış {ko['bakis_deg']:.0f}°, dinleyen {yon:.0f}° yönünde)")
        for kid, v in k["karakterler"].items():
            e = v["ekran"]
            if kid == omuz.get(n):
                # Kamera omzun hemen arkasına kurulur: omuz kadraj kenarında görünür ama baş/göğüs/ayak
                # noktaları kadraj dışına düşer. Bu karakter için kadraj kontrolü yanlış alarm verir.
                continue
            if not (_kadrajda(e["bas"]) or _kadrajda(e["govde"])):
                # Shot listesindeki karakterler o planda görünmesi gerekenlerdir.
                hedef = r["hatalar"] if kid in sh["characters"] else r["uyarilar"]
                hedef.append(f"'{kid}' kadrajda değil")
            if v["bas_ortulu"] and kid == ozne.get(n):
                r["hatalar"].append(f"öznenin ('{kid}') başı '{v['bas_ortulu']}' arkasında kalıyor")
        d = sh.get("dialogue")
        if d and sh.get("lip_sync") and d["speaker"] in k["karakterler"]:
            v = k["karakterler"][d["speaker"]]
            if not _kadrajda(v["ekran"]["bas"]) or v["bas_ortulu"]:
                r["hatalar"].append(f"lip-sync var ama konuşan '{d['speaker']}' yüzü görünmüyor")
        if blocking["set"]["duvarlar"] and (abs(k["kamera"][0]) > W or k["kamera"][1] > D):
            r["hatalar"].append("kamera duvarın dışında; görüntü duvarla kapanır")
        if onceki:
            ortak = sorted(set(k["karakterler"]) & set(onceki["karakterler"]))
            if len(ortak) >= 2:
                a, b = ortak[0], ortak[1]
                if _kamera_tarafi(k["kamera"], k["karakterler"][a], k["karakterler"][b]) != \
                        _kamera_tarafi(onceki["kamera"], onceki["karakterler"][a], onceki["karakterler"][b]):
                    r["uyarilar"].append(f"180 derece kuralı: kamera shot {onceki['shot']}'e göre {a}–{b} "
                                         "ekseninin öbür tarafına geçti")
            for kid in ortak:
                o, s_ = onceki["karakterler"][kid], k["karakterler"][kid]
                if ((o["x"] - s_["x"]) ** 2 + (o["y"] - s_["y"]) ** 2) ** 0.5 > KONUM_SICRAMASI_M \
                        and "walk" not in sh["action"].lower():
                    r["uyarilar"].append(f"'{kid}' shot {onceki['shot']}'den bu yana yürümeden yer değiştirdi")
        onceki = k
    return sonuc


def llm_juri(meta: dict, shots: dict, saglayici: str = "deepseek") -> tuple[dict, dict]:
    from llm import sor_json

    plan = {s["shot"]: s for s in shots["shots"]}
    renkler = ", ".join(f"{k} = {r} manken" for k, r in meta["renkler"].items())
    satirlar = [f"Renkler: {renkler}.", "", "Planlar (görseller bu sırayla ekli):"]
    for k in meta["shots"]:
        sh = plan[k["shot"]]
        d = f" | konuşan: {sh['dialogue']['speaker']}" if sh.get("dialogue") else ""
        satirlar.append(f"- shot {k['shot']}: {sh['size']}, {sh['angle']}, {sh['movement']} | "
                        f"karakterler: {', '.join(sh['characters']) or '-'}{d} | {sh['action']}")
    satirlar.append("\nBu previz'i değerlendir.")
    gorseller = [Path(k["render"]) for k in meta["shots"]]
    return sor_json(_oku(JURI_PROMPT), "\n".join(satirlar), saglayici, gorseller=gorseller)


def juri(cikti: Path, shots: dict, blocking: dict, saglayici: str = "deepseek", llm_cevap: dict | None = None) -> dict:
    meta = _json(cikti / "previz_meta.json")
    geo = geometri_juri(meta, shots, blocking)
    bilgi = {}
    if llm_cevap is None:
        llm_cevap, bilgi = llm_juri(meta, shots, saglayici)
    lp = {s["shot"]: s for s in llm_cevap.get("shots", [])}
    satirlar, geri = [], []
    for n, g in sorted(geo.items()):
        l = lp.get(n, {})
        puanlar = [l.get(a) for a in ("kadraj", "sahneleme", "okunurluk") if isinstance(l.get(a), (int, float))]
        ort = round(sum(puanlar) / len(puanlar), 1) if puanlar else None
        gecti = not g["hatalar"] and ort is not None and ort >= ESIK
        satirlar.append({"shot": n, "puan": ort, "gecti": gecti, **g, "llm": l})
        geri += [f"shot {n}: {h}" for h in g["hatalar"]]
        if l.get("sorun") and not gecti:
            geri.append(f"shot {n}: {l['sorun']}")
    sur = llm_cevap.get("sureklilik")
    geri += [x for x in llm_cevap.get("duzeltme_onerisi", []) if x]
    karar = "onay" if all(s["gecti"] for s in satirlar) and (sur is None or sur >= ESIK) else "yeniden_blokla"
    rapor = {"karar": karar, "sureklilik": sur, "sureklilik_notu": llm_cevap.get("sureklilik_notu", ""),
             "shots": satirlar, "geri_bildirim": geri, "model_bilgi": bilgi}
    _yaz(cikti / "previz_juri.json", rapor)
    print(f"[jüri] {bilgi.get('sure_sn', '-')} sn")
    for s in satirlar:
        l = s["llm"]
        print(f"  shot {s['shot']:>2}: {'GEÇTİ ' if s['gecti'] else 'KALDI '} puan {s['puan']} "
              f"(kadraj {l.get('kadraj')}, sahneleme {l.get('sahneleme')}, okunurluk {l.get('okunurluk')})"
              + (f" | {l['sorun']}" if l.get("sorun") else ""))
        for h in s["hatalar"]:
            print(f"           GEOMETRİ HATA  {h}")
        for u in s["uyarilar"]:
            print(f"           GEOMETRİ UYARI {u}")
    print(f"  süreklilik: {sur} — {rapor['sureklilik_notu']}")
    print(f"KARAR: {karar.upper()}")
    return rapor


# ---------------------------------------------------------------- CLI

def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Previz: Blender'da kaba sahne + previz jürisi")
    alt = ap.add_subparsers(dest="komut", required=True)
    for ad in ("hepsi", "blokla"):
        p = alt.add_parser(ad)
        p.add_argument("sahne", type=Path)
        p.add_argument("shots", type=Path)
        p.add_argument("--cikti", type=Path, required=True)
        p.add_argument("--saglayici", default="deepseek")
        p.add_argument("--ornek", type=int, default=16)
        p.add_argument("--azami-tur", type=int, default=2, help="hepsi: jüri reddederse en fazla kaç blocking turu")
        p.add_argument("--devam", action="store_true",
                       help="hepsi: <cikti>/blocking.json ve previz_juri.json'dan devam et (ilk blocking turunu atla)")
    p = alt.add_parser("kur")
    p.add_argument("blocking", type=Path)
    p.add_argument("shots", type=Path)
    p.add_argument("--cikti", type=Path, required=True)
    p.add_argument("--ornek", type=int, default=16)
    p = alt.add_parser("juri")
    p.add_argument("cikti", type=Path)
    p.add_argument("shots", type=Path)
    p.add_argument("--saglayici", default="deepseek")
    p.add_argument("--llm-cevap", type=Path, help="Modelin yerine hazır jüri cevabı")
    a = ap.parse_args(argv)

    try:
        if a.komut in ("hepsi", "blokla"):
            sahne, shots = _json(a.sahne), _json(a.shots)
            if a.komut == "blokla":
                blokla(sahne, shots, a.cikti, a.saglayici)
                return 0
            geri, onceki_bl = None, None
            if a.devam:
                onceki_bl, eski = _json(a.cikti / "blocking.json"), _json(a.cikti / "previz_juri.json")
                geri = ["Not: mankenlerde el ve aksesuar (pipo, telsiz vb.) yok; bunlarla ilgili önerileri yoksay, "
                        "yalnızca konum, bakış, poz ve kamerayı düzelt."] + eski["geri_bildirim"] +[f"shot {s['shot']}: {u}" for s in eski["shots"] for u in s["uyarilar"]]
                print(f"[devam] önceki jüriden {len(geri)} geri bildirim")
            for tur in range(1, a.azami_tur + 1):
                print(f"\n===== previz turu {tur}/{a.azami_tur} =====")
                bl = blokla(sahne, shots, a.cikti, a.saglayici, geri, onceki_bl)
                kur(a.cikti / "blocking.json", a.shots, a.cikti, a.ornek)
                r = juri(a.cikti, shots, bl, a.saglayici)
                _yaz(a.cikti / f"previz_juri_tur{tur}.json", r)
                if r["karar"] == "onay":
                    return 0
                # Geometri uyarıları da (180 derece, bakış yönü) geri bildirime eklenir.
                geri = r["geri_bildirim"] + [f"shot {s['shot']}: {u}" for s in r["shots"] for u in s["uyarilar"]]
                onceki_bl = bl
            return 1
        elif a.komut == "kur":
            kur(a.blocking, a.shots, a.cikti, a.ornek)
        else:
            r = juri(a.cikti, _json(a.shots), _json(a.cikti / "blocking.json"), a.saglayici,
                     _json(a.llm_cevap) if a.llm_cevap else None)
            return 0 if r["karar"] == "onay" else 1
    except Exception as e:
        print(f"DURDU: {type(e).__name__}: {e}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
