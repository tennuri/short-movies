"""script2shot köprüsü: eğitilmiş shot list modelini (script2shot v5) kitap → video zincirine bağlar.

Zincirde shot listesi LLM'e yazdırılıyor (shot_list.py). Bu modül araya girer:
  1. fountain  sahne_SXX.json (Türkçe senaryo satırları) -> İngilizce Fountain; satır numaraları korunur
               (v5 İngilizce senaryoyla eğitildi). Çeviri LLM ile, sahne başına bir çağrı.
  2. GPU       script2shot/cikar_v3.py v5 ile shot list üretir (H100 pod'unda; bu adım
               dışarıda çalışır, watcher "dis_bekliyor" durumunda bekler).
  3. oneri     v5 çıktısını shot_list şemasının sözlüğüne çevirir ve shot list LLM'ine
               "kamera önerisi" olarak verilecek metni üretir. Süre, diyalog ve şema kuralları LLM'de kalır.

Watcher'da açmak için proje.json'a "script2shot": true yazın. Dosyalar bölüm klasöründe:
    s2s_girdi.jsonl       her satırda {"ad": "S01", "fountain": "..."} (cikar_v3 girdisi)
    s2s_satir_harita.json {"S01": {"2": 1, ...}}  Fountain satırı -> senaryo satir_no
    s2s_cikti.jsonl       cikar_v3 çıktısı (pod'dan indirilir)
    s2s_oneri.json        {"metin": {"S01": "..."}, "yapi": {...}}

Pod'da (v5 LoRA /workspace/egitim_v5/run/lora ya da SCRIPT2SHOT_LORA), repodaki script2shot/ klasöründen:
    sh pod_cikarim.sh s2s_girdi.jsonl s2s_cikti.jsonl   # cikar_v3.py --tekrar 3 --cekim-sayisi oto

Elle kullanım:
    python script2shot_kopru.py fountain diziler/kasagi/b01 --bible diziler/kasagi/bible.json [--saglayici kimi]
    python script2shot_kopru.py oneri diziler/kasagi/b01 --bible diziler/kasagi/bible.json
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

TR = str.maketrans("çğıöşüÇĞİÖŞÜâîûÂÎÛ", "cgiosuCGIOSUaiuAIU")
ZAMAN = {"gunduz": "DAY", "gece": "NIGHT", "sabah": "MORNING", "aksam": "EVENING",
         "safak": "DAWN", "alacakaranlik": "DUSK", "ogle": "DAY"}

BOY = {"Extreme Wide": "extreme wide shot", "Wide": "wide shot", "Medium Wide": "medium wide shot",
       "Medium": "medium shot", "Medium Close Up": "medium close-up", "Close Up": "close-up",
       "Extreme Close Up": "extreme close-up"}
KADRAJ_BOY = {"Insert": "insert", "Over the shoulder": "over-the-shoulder", "POV": "point of view",
              "Point of view": "point of view"}
ACI = {"Eye level": "eye level", "Low angle": "low angle", "High angle": "high angle",
       "Aerial": "top-down", "Overhead": "top-down", "Ground level": "floor level",
       "Dutch angle": "eye level"}  # şemada Dutch yok


def hareket(m: str | None) -> str:
    m = (m or "Static").lower()
    if "handheld" in m:
        return "handheld"
    if "pan" in m:
        return "slow pan"
    if "push" in m or "dolly in" in m or "zoom in" in m:
        return "slow push-in"
    if "pull" in m or "dolly out" in m or "zoom out" in m:
        return "pull back"
    if "dolly" in m or "truck" in m or "track" in m:
        return "tracking"
    if "crane" in m or "boom" in m or "tilt" in m:
        return "crane"
    return "static"


def fountain_adi(ad: str) -> str:
    return re.sub(r"[^A-Z0-9 ]", "", ad.translate(TR).upper()).strip() or "CHARACTER"


def ad_haritasi(bible: dict) -> dict[str, str]:
    """karakter_id -> Fountain adı (ASCII, büyük harf). Eylem satırlarında karakterler ilk adla geçtiği için
    ("Yuvraaj Singh Rana (Kabir Singh)" -> YUVRAAJ) ilk ad kullanılır; çakışırsa tam ad."""
    tam = {c["id"]: fountain_adi(c["name"].split("(")[0]) for c in bible["characters"]}
    ilk = {k: (v.split() or [v])[0] for k, v in tam.items()}
    sayac = {}
    for v in ilk.values():
        sayac[v] = sayac.get(v, 0) + 1
    return {k: (ilk[k] if sayac[ilk[k]] == 1 else tam[k]) for k in tam}


# ---------------------------------------------------------------- 1) Türkçe sahne -> İngilizce Fountain

CEVIRI_SISTEM = """You translate Turkish screenplay lines into concise, natural English screenplay prose.
Return only JSON: {"satirlar": [{"satir_no": <int>, "en": "<English>"}]} with one entry per input line, same satir_no.
Rules: present tense; action lines stay visual and short; dialogue keeps meaning and tone; do not merge, split,
add or drop lines; write character names exactly as given in the name list (uppercase in action lines is fine)."""


def ceviri_istemi(sahne: dict, adlar: dict[str, str]) -> str:
    kullanilan = {k for s in sahne["satirlar"] for k in s.get("karakter_idler", []) + [s.get("karakter_id")] if k}
    satirlar = []
    for s in sahne["satirlar"]:
        metin = s.get("metin") or s.get("replik") or s.get("gecis") or ""
        satirlar.append({"satir_no": s["satir_no"], "tip": s["tip"], "tr": metin})
    return ("Names (use exactly): " + ", ".join(adlar[k] for k in sorted(kullanilan) if k in adlar)
            + "\n\nLines:\n" + json.dumps(satirlar, ensure_ascii=False))


def fountain_yap(sahne: dict, bible: dict, ingilizce: dict[int, str]) -> tuple[str, dict[int, int]]:
    """Sahne + satır çevirileri -> (Fountain metni, {fountain satırı: satir_no}).

    Her senaryo satırı Fountain'de tam bir satır olur (v3_bicim.fountain_satirlari ile aynı bölme):
    1. satır sahne başlığı, sonra senaryo satırları sırayla."""
    adlar = ad_haritasi(bible)
    mekanlar = {m["id"]: m.get("name", m["id"]) for m in bible.get("locations", [])}
    b = sahne["baslik_satiri"]
    ic = "INT." if b["ic_dis"].upper().startswith("IC") else "EXT."
    mekan = fountain_adi(mekanlar.get(b["mekan_id"], b["mekan_id"]))
    bloklar = [f"{ic} {mekan} - {ZAMAN.get(b['zaman'], 'DAY')}"]
    harita = {}
    for s in sahne["satirlar"]:
        en = " ".join(ingilizce[s["satir_no"]].split())
        if s["tip"] == "diyalog":
            ad = adlar.get(s["karakter_id"], fountain_adi(s["karakter_id"]))
            kaynak = s.get("ses_kaynagi", "ekranda")
            ek = {"ekran_disi": "\n(off screen)", "ic_ses": "\n(voice-over)", "telefon": "\n(on the phone)"}.get(kaynak, "")
            bloklar.append(f"{ad}{ek}\n{en}")
        elif s["tip"] == "gecis":
            bloklar.append(en.upper().rstrip(":") + ":")
        else:
            if re.match(r"^(INT|EXT|I/E)[ .]", en):  # başlık sanılmasın
                en = "The scene: " + en
            bloklar.append(en)
        harita[len(bloklar)] = s["satir_no"]
    return "\n\n".join(bloklar), harita


def cevir(sahne: dict, bible: dict, saglayici: str) -> dict[int, str]:
    from llm import sor_json

    istem = ceviri_istemi(sahne, ad_haritasi(bible))
    beklenen = {s["satir_no"] for s in sahne["satirlar"]}
    ing: dict[int, str] = {}
    for _ in range(2):
        cevap, _ = sor_json(CEVIRI_SISTEM, istem, saglayici)
        ing = {int(x["satir_no"]): x["en"] for x in cevap.get("satirlar", []) if str(x.get("en", "")).strip()}
        if set(ing) == beklenen:
            return ing
        istem += f"\n\nYour previous answer covered {sorted(ing)}; it must cover exactly {sorted(beklenen)}."
    raise ValueError(f"{sahne['sahne_id']} çevirisi eksik: {sorted(beklenen - set(ing))}")


# v5 uzun sahnede çekim bütçesini ilk satırlara harcıyor (Kaşağı b02 S02: 30 çekimin 29'u satır 1–2'de,
# kalan 23 satıra 1 çekim). Uzun sahneler v5'e en fazla AZAMI_SATIR içerik satırlık parçalarla verilir;
# her parçanın çekim hedefi (cikar_v3 "oto": kelime/12) kendi metninden hesaplanır.
AZAMI_SATIR = 10
PARCA = "~"  # parça adı: S02~1, S02~2 ...


def parcala(sid: str, fountain: str, harita: dict[int, int], azami: int = AZAMI_SATIR) -> list[tuple[str, str, dict]]:
    """(ad, fountain, {parça satırı: satir_no}) listesi. Kısa sahne tek parça, adı değişmez.
    Bloklar "\\n\\n" ile ayrılır (fountain_yap); 1. blok başlık, her parçanın başına tekrar konur."""
    harita = {int(k): v for k, v in harita.items()}
    bloklar = fountain.split("\n\n")
    baslik, icerik = bloklar[0], bloklar[1:]
    if len(icerik) <= azami:
        return [(sid, fountain, {str(k): v for k, v in harita.items()})]
    n = -(-len(icerik) // azami)  # eşit boylu parça sayısı
    boy = -(-len(icerik) // n)
    sonuc = []
    for p, bas in enumerate(range(0, len(icerik), boy), 1):
        parca = icerik[bas:bas + boy]
        h = {str(i + 2): harita[bas + i + 2] for i in range(len(parca)) if (bas + i + 2) in harita}
        sonuc.append((f"{sid}{PARCA}{p}", "\n\n".join([baslik] + parca), h))
    return sonuc


def girdi_hazirla(bolum: Path, sahneler: dict[str, dict], bible: dict, saglayici: str) -> None:
    satirlar, haritalar = [], {}
    for sid, sahne in sahneler.items():
        f, h = fountain_yap(sahne, bible, cevir(sahne, bible, saglayici))
        for ad, pf, ph in parcala(sid, f, h):
            satirlar.append({"ad": ad, "fountain": pf})
            haritalar[ad] = ph
    (bolum / "s2s_girdi.jsonl").write_text("".join(json.dumps(s, ensure_ascii=False) + "\n" for s in satirlar),
                                           encoding="utf-8")
    (bolum / "s2s_satir_harita.json").write_text(json.dumps(haritalar, ensure_ascii=False, indent=1), encoding="utf-8")


# ---------------------------------------------------------------- 3) v5 çıktısı -> kamera önerisi

def bozukluk(sl: dict, satir_sayisi: int) -> float:
    """0 = iyi. Yığılma: bir beat'in çekim payı ile satır payı arasındaki en büyük fark (b02 S02: 0,88).
    Tekrar: art arda aynı (boy, kadraj, kadrajdakiler) deseninin 2'li gidip gelmeyle sürdüğü en uzun dizinin payı."""
    beats = sl.get("beats") or []
    cekimler = [s for b in beats for s in b["shots"]]
    if not cekimler:
        return 9.0
    icerik = max(satir_sayisi - 1, 1)  # başlık hariç
    yigilma = max(len(b["shots"]) / len(cekimler)
                  - (min(b["lines"][1], satir_sayisi) - max(b["lines"][0], 2) + 1) / icerik for b in beats)
    desen = [(s.get("shot_size"), s.get("shot_framing"), tuple(s.get("in_frame") or [])) for s in cekimler]
    en_uzun = uzun = 1
    for i in range(2, len(desen)):
        uzun = uzun + 1 if desen[i] == desen[i - 2] else 1
        en_uzun = max(en_uzun, uzun)
    return max(yigilma, 0.0) + (en_uzun + 1) / len(desen) if en_uzun >= 4 else max(yigilma, 0.0)


def cikti_oku(yol: Path) -> dict[str, dict]:
    """Her ad (sahne ya da parça) için geçerli denemeler arasından en az bozuk olanın shot list'i."""
    adaylar: dict[str, list] = {}
    for l in yol.read_text(encoding="utf-8").splitlines():
        if l.strip():
            j = json.loads(l)
            if j.get("gecerli"):
                adaylar.setdefault(j["ad"], []).append((bozukluk(j["shot_list"], len(j.get("satirlar") or [])),
                                                        j.get("deneme", 0), j["shot_list"]))
    # Çekim sayısı serbestken v5 bazen bütün parçayı tek beat'e yığar (1 çekim, 9 satır): bozukluk puanı bunu 0
    # sayar. Çok beat'li deneme varsa tek beat'liler elenir (In His Shadows b01, 2026-11-29).
    def sec(a):
        cok = [x for x in a if len(x[2].get("beats") or []) > 1]
        return min(cok or a, key=lambda x: (x[0], x[1]))[2]
    return {ad: sec(a) for ad, a in adaylar.items()}


def cekim_cevir(s: dict, adlardan_id: dict[str, str]) -> dict:
    boy = KADRAJ_BOY.get(s.get("shot_framing")) or BOY.get(s.get("shot_size"), "medium shot")
    kadrajda = [adlardan_id[a.upper()] for a in s.get("in_frame", []) if a.upper() in adlardan_id]
    return {"size": boy, "angle": ACI.get(s.get("camera_angle"), "eye level"),
            "movement": hareket(s.get("camera_movement")), "characters": kadrajda,
            "people": s.get("people"), "framing": s.get("shot_framing"), "lens": s.get("lens_size"),
            "lighting": ", ".join(x for x in (s.get("lighting_type"), s.get("lighting_condition")) if x),
            "composition": s.get("composition"), "kural": s.get("kaynak")}


def oneri_uret(shot_list: dict, harita: dict[str, int], bible: dict) -> tuple[list[dict], str]:
    """v5 beat'leri -> (yapısal öneri, LLM'e verilecek metin). Beat satırları senaryo satir_no'suna çevrilir."""
    adlardan_id = {v: k for k, v in ad_haritasi(bible).items()}
    yapi, metin = [], []
    for b in shot_list["beats"]:
        nolar = [harita[str(i)] for i in range(b["lines"][0], b["lines"][1] + 1) if str(i) in harita]
        if not nolar:  # yalnız sahne başlığını kapsayan beat: ilk satıra bağla
            nolar = [min(harita.values())]
        cekimler = [cekim_cevir(s, adlardan_id) for s in b["shots"]]
        yapi.append({"satirlar": [min(nolar), max(nolar)], "cekimler": cekimler})
        aralik = f"{min(nolar)}" if min(nolar) == max(nolar) else f"{min(nolar)}–{max(nolar)}"
        for c in cekimler:
            kim = ", ".join(c["characters"]) or ("kimse" if c["people"] == 0 else "-")
            ek = f", {c['framing']}" if c["framing"] not in (None, "Single") else ""
            ek += f", ışık: {c['lighting']}" if c["lighting"] else ""
            ek += " (senaryo talimatı)" if c["kural"] else ""
            metin.append(f"- satır {aralik}: {c['size']}, {c['angle']}, {c['movement']}{ek}; kadrajda: {kim}")
    return yapi, "\n".join(metin)


def oneriler(bolum: Path, bible: dict) -> dict[str, str]:
    haritalar = json.loads((bolum / "s2s_satir_harita.json").read_text(encoding="utf-8"))
    sonuc, yapilar = {}, {}
    cikti = cikti_oku(bolum / "s2s_cikti.jsonl")
    for ad in sorted(cikti, key=lambda a: (a.split(PARCA)[0], int(a.split(PARCA)[1]) if PARCA in a else 0)):
        if ad not in haritalar:  # eski çıktıdan kalan, artık parçalanmış ad
            continue
        sid = ad.split(PARCA)[0]
        y, m = oneri_uret(cikti[ad], haritalar[ad], bible)
        yapilar.setdefault(sid, []).extend(y)
        sonuc[sid] = (sonuc[sid] + "\n" + m) if sid in sonuc else m
    (bolum / "s2s_oneri.json").write_text(json.dumps({"metin": sonuc, "yapi": yapilar}, ensure_ascii=False, indent=1),
                                          encoding="utf-8")
    return sonuc


# ---------------------------------------------------------------- CLI

def main(argv=None) -> int:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("komut", choices=["fountain", "oneri"])
    p.add_argument("bolum", type=Path)
    p.add_argument("--bible", type=Path, required=True)
    p.add_argument("--saglayici", default="deepseek")
    a = p.parse_args(argv)
    bible = json.loads(a.bible.read_text(encoding="utf-8"))
    if a.komut == "fountain":
        sahneler = {y.stem.split("_", 1)[1]: json.loads(y.read_text(encoding="utf-8"))
                    for y in sorted(a.bolum.glob("sahne_S*.json"))}
        girdi_hazirla(a.bolum, sahneler, bible, a.saglayici)
        print(f"{len(sahneler)} sahne -> {a.bolum / 's2s_girdi.jsonl'}")
    else:
        for sid, m in oneriler(a.bolum, bible).items():
            print(f"## {sid}\n{m}\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
