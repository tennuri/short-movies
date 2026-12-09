"""Kitaptan dizi biblesi: hiyerarşik özetleme ile.

Adımlar:
  1. temizle + parçala : metin paragraf sınırlarından ~N karakterlik parçalara bölünür
  2. özetle (map)       : her parça ayrı bir LLM çağrısıyla özetlenir (paralel)
  3. birleştir (reduce) : tüm parça özetlerinden tek bible çıkar
  4. doğrula            : şema + kimlik tekilliği + bölüm dökümü tutarlılığı

    python kitap_bible.py kitaplar/kasagi.txt --dizi-id kasagi --eser "Kaşağı" --yazar "Ömer Seyfettin" \
        --lisans "Kamu malı (yazar 1920'de öldü)" --bolum-sayisi 3 --format short --cikti bible_kasagi.json

Ara çıktılar <cikti>_parcalar.json (parça özetleri) olarak saklanır; --parcalar-hazir ile 2. adım atlanır.
Ayrıca bible'daki ses profilleri prompt_olustur.py'nin beklediği listeye çevrilebilir: ses_profilleri(bible).
"""
from __future__ import annotations

import argparse
import html
import json
import re
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import jsonschema

KLASOR = Path(__file__).parent
SEMA = KLASOR / "bible.schema.json"
OZET_PROMPT = KLASOR / "kitap_ozet_prompt.md"
BIBLE_PROMPT = KLASOR / "bible_prompt.md"


def _oku(y: Path) -> str:
    return y.read_text(encoding="utf-8")


def _yaz(y: Path, veri) -> None:
    y.write_text(json.dumps(veri, ensure_ascii=False, indent=2), encoding="utf-8")


# ---------------------------------------------------------------- 1) temizle, parçala

def temizle(metin: str) -> str:
    """Düz metin ya da Wikisource wikitext'ini okunur düz metne çevirir."""
    metin = html.unescape(metin)
    metin = re.sub(r"\{\{[^{}]*\}\}", "", metin)                    # şablonlar
    metin = re.sub(r"\[\[(?:[^|\]]*\|)?([^\]]*)\]\]", r"\1", metin)  # [[bağlantı|metin]]
    metin = re.sub(r"<[^>]+>", "", metin)                            # html etiketleri
    metin = re.sub(r"^=+\s*(.*?)\s*=+\s*$", r"\1", metin, flags=re.M)  # == başlık ==
    metin = re.sub(r"^:+\s*", "", metin, flags=re.M)                 # wikitext girinti
    metin = re.sub(r"'{2,}", "", metin)                              # ''italik'' / '''kalın'''
    metin = re.sub(r"^(?:Kategori|Category):.*$", "", metin, flags=re.M)  # Wikisource kategori etiketleri
    metin = re.sub(r"\n{3,}", "\n\n", metin)
    return metin.strip()


def parcala(metin: str, azami: int = 8000) -> list[str]:
    """Paragraf sınırlarından böler; hiçbir paragraf ortadan kesilmez."""
    paragraflar = [p for p in re.split(r"\n\s*\n", metin) if p.strip()]
    parcalar, simdiki = [], ""
    for p in paragraflar:
        if simdiki and len(simdiki) + len(p) > azami:
            parcalar.append(simdiki.strip())
            simdiki = ""
        simdiki += p + "\n\n"
    if simdiki.strip():
        parcalar.append(simdiki.strip())
    return parcalar


# ---------------------------------------------------------------- 2) özetle

def parca_ozetle(no: int, toplam: int, parca: str, saglayici: str) -> tuple[dict, dict]:
    from llm import sor_json

    user = f"Parça {no} / {toplam}:\n\n{parca}\n\nBu parçayı özetle. parca_no {no}. Yalnızca JSON döndür."
    for deneme in range(3):  # geçersiz JSON (In His Shadows, deepseek-flash) aynı istekle tekrar sorulur
        try:
            ozet, bilgi = sor_json(_oku(OZET_PROMPT), user, saglayici)
            break
        except ValueError as e:  # json.JSONDecodeError da ValueError
            if deneme == 2:
                raise
            print(f"   [özet] parça {no}: geçersiz JSON ({e}), tekrar")
            user_ek = "\n\nÖnceki cevabın geçerli JSON değildi. Yalnızca tek bir geçerli JSON nesnesi döndür."
            if not user.endswith(user_ek):
                user += user_ek
    ozet["parca_no"] = no
    return ozet, bilgi


def hepsini_ozetle(parcalar: list[str], saglayici: str, paralel: int | None = None,
                   ara_klasor: Path | None = None) -> list[dict]:
    """ara_klasor verilirse her parçanın özeti NN.json olarak yazılır; yarıda kalan iş oradan sürer."""
    from llm import AZAMI_ESZAMANLI

    paralel = paralel or AZAMI_ESZAMANLI.get(saglayici, 1)

    def tek(i: int, p: str):
        yol = ara_klasor / f"{i:02d}.json" if ara_klasor else None
        if yol and yol.exists():
            return json.loads(yol.read_text(encoding="utf-8")), {"sure_sn": 0}
        ozet, bilgi = parca_ozetle(i, len(parcalar), p, saglayici)
        if yol:
            yol.parent.mkdir(parents=True, exist_ok=True)
            yol.write_text(json.dumps(ozet, ensure_ascii=False, indent=1), encoding="utf-8")
        return ozet, bilgi

    with ThreadPoolExecutor(max_workers=paralel) as ex:
        isler = [ex.submit(tek, i, p) for i, p in enumerate(parcalar, 1)]
        sonuclar = [f.result() for f in isler]
    for ozet, bilgi in sonuclar:
        print(f"[özet] parça {ozet['parca_no']}: {bilgi['sure_sn']} sn, {len(ozet.get('karakterler', []))} karakter, "
              f"{len(ozet.get('olaylar', []))} olay")
    return [o for o, _ in sonuclar]


# ---------------------------------------------------------------- 3) birleştir

def bible_mesajlari(ozetler: list[dict], dizi_id: str, kaynak: dict, bolum_sayisi: int, format_: str,
                    geri_bildirim: list[str] | None = None, onceki: dict | None = None) -> dict[str, str]:
    sistem = _oku(BIBLE_PROMPT).replace("{{SEMA}}", _oku(SEMA).strip())
    sure = "1,5–2 dakikalık dikey bölümler (1–3 detaylı sahne, sahne başı 20–120 sn)" if format_ == "short" else "20–40 dakikalık bölümler"
    user = [
        f"dizi_id: \"{dizi_id}\"",
        f"Kaynak: {kaynak['eser']} — {kaynak['yazar']}. Lisans: {kaynak['lisans']}",
        f"Format: {sure}. Bölüm sayısı: {bolum_sayisi}.",
        f"Parça sayısı: {len(ozetler)}.",
        "",
        "# Parça özetleri",
        json.dumps(ozetler, ensure_ascii=False, indent=1),
    ]
    if geri_bildirim:
        user += ["", "# Önceki bible'da doğrulayıcının bulduğu sorunlar (düzelt)", *[f"- {g}" for g in geri_bildirim],
                 "", "Önceki bible:", json.dumps(onceki, ensure_ascii=False)]
    user.append("\nBible'ı yaz. Yalnızca JSON döndür.")
    return {"system": sistem, "user": "\n".join(user)}


def dogrula_bible(bible: dict, parca_sayisi: int | None = None,
                  bolum_sayisi: int | None = None) -> tuple[list[str], list[str]]:
    hatalar = [f"şema: {'/'.join(map(str, e.path)) or '(kök)'}: {e.message}"
               for e in jsonschema.Draft202012Validator(json.loads(_oku(SEMA))).iter_errors(bible)]
    if hatalar:
        return hatalar, []
    uyarilar: list[str] = []
    for alan in ("characters", "locations"):
        idler = [x["id"] for x in bible[alan]]
        tekrar = sorted({i for i in idler if idler.count(i) > 1})
        if tekrar:
            hatalar.append(f"{alan}: tekrarlanan kimlik {', '.join(tekrar)}")
    nolar = [b["bolum_no"] for b in bible["bolum_dokumu"]]
    if nolar != list(range(1, len(nolar) + 1)):
        hatalar.append(f"bolum_dokumu numaraları 1'den kesintisiz olmalı: {nolar}")
    if bolum_sayisi and len(nolar) != bolum_sayisi:
        hatalar.append(f"{bolum_sayisi} bölüm istendi, {len(nolar)} geldi")
    if parca_sayisi:
        kullanilan = {p for b in bible["bolum_dokumu"] for p in b["kitap_parcalari"]}
        for p in sorted(kullanilan - set(range(1, parca_sayisi + 1))):
            hatalar.append(f"bolum_dokumu olmayan parça {p}'ye dayanıyor")
        for p in sorted(set(range(1, parca_sayisi + 1)) - kullanilan):
            uyarilar.append(f"parça {p} hiçbir bölümde kullanılmıyor")
    uyarilar += turkce_uyarilari(bible)
    return hatalar, uyarilar


TURKCE_HARF = re.compile(r"[çğıöşüÇĞİÖŞÜ]")


def turkce_uyarilari(bible: dict) -> list[str]:
    """Video/görüntü modeline giden İngilizce alanlarda Türkçe harf: karakter ve mekân visual'ı, style."""
    uyarilar = []
    for alan in ("characters", "locations"):
        for x in bible.get(alan, []):
            if TURKCE_HARF.search(x.get("visual") or ""):
                uyarilar.append(f"{x['id']}.visual Türkçe görünüyor; video modeli için İngilizce olmalı")
    if TURKCE_HARF.search(bible.get("style") or ""):
        uyarilar.append("style Türkçe görünüyor; video prompt'larına eklendiği için İngilizce olmalı")
    return uyarilar


def bible_uret(ozetler: list[dict], dizi_id: str, kaynak: dict, bolum_sayisi: int, format_: str,
               saglayici: str) -> tuple[dict, list[str]]:
    from llm import sor_json

    m = bible_mesajlari(ozetler, dizi_id, kaynak, bolum_sayisi, format_)
    bible, bilgi = sor_json(m["system"], m["user"], saglayici)
    hatalar, uyarilar = dogrula_bible(bible, len(ozetler), bolum_sayisi)
    print(f"[bible] {bilgi['sure_sn']} sn | {len(hatalar)} hata, {len(uyarilar)} uyarı")
    if hatalar:
        m = bible_mesajlari(ozetler, dizi_id, kaynak, bolum_sayisi, format_, hatalar, bible)
        bible, bilgi = sor_json(m["system"], m["user"], saglayici)
        hatalar, uyarilar = dogrula_bible(bible, len(ozetler), bolum_sayisi)
        print(f"[bible düzeltme turu] {bilgi['sure_sn']} sn | {len(hatalar)} hata, {len(uyarilar)} uyarı")
    for x in hatalar:
        print(f"   HATA   {x}")
    for x in uyarilar:
        print(f"   UYARI  {x}")
    return bible, hatalar


def ses_profilleri(bible: dict) -> list[dict]:
    """prompt_olustur.py (Screenplay LLM) ses profili listesine çevirir."""
    return [{"karakter_id": c["id"], "ad": c["name"], **({"yas": c["yas"]} if "yas" in c else {}), **c["ses_profili"]}
            for c in bible["characters"]]


# ---------------------------------------------------------------- CLI

def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Kitaptan dizi biblesi")
    ap.add_argument("kitap", type=Path)
    ap.add_argument("--dizi-id", required=True)
    ap.add_argument("--eser", required=True)
    ap.add_argument("--yazar", required=True)
    ap.add_argument("--lisans", required=True)
    ap.add_argument("--bolum-sayisi", type=int, default=3)
    ap.add_argument("--format", default="short", choices=["short", "bolum"])
    ap.add_argument("--parca", type=int, default=8000, help="parça başına azami karakter")
    ap.add_argument("--saglayici", default="deepseek")
    ap.add_argument("--cikti", type=Path, required=True)
    ap.add_argument("--parcalar-hazir", action="store_true", help="kayıtlı parça özetlerini kullan")
    a = ap.parse_args(argv)

    ara = a.cikti.with_name(a.cikti.stem + "_parcalar.json")
    try:
        metin = temizle(_oku(a.kitap))
        parcalar = parcala(metin, a.parca)
        print(f"[metin] {len(metin)} karakter -> {len(parcalar)} parça ({', '.join(str(len(p)) for p in parcalar)})")
        if a.parcalar_hazir and ara.exists():
            ozetler = json.loads(_oku(ara))
        else:
            ozetler = hepsini_ozetle(parcalar, a.saglayici)
            _yaz(ara, ozetler)
        kaynak = {"eser": a.eser, "yazar": a.yazar, "lisans": a.lisans}
        bible, hatalar = bible_uret(ozetler, a.dizi_id, kaynak, a.bolum_sayisi, a.format, a.saglayici)
        _yaz(a.cikti, bible)
        print(f"-> {a.cikti}: {len(bible.get('characters', []))} karakter, {len(bible.get('locations', []))} mekân, "
              f"{len(bible.get('bolum_dokumu', []))} bölüm")
        return 1 if hatalar else 0
    except Exception as e:
        print(f"DURDU: {type(e).__name__}: {e}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
