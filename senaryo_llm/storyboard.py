"""Storyboard: shot listesinden plan başına anahtar kare prompt'u ve görsel pano üretir.

İki komut:
  promptlar  her plan için görsel üretim prompt'u (Flux / ComfyUI'ye verilecek)
  pano       planları tek sayfalık storyboard'a dizer (HTML; istenirse PNG)

Kullanım:
    python storyboard.py promptlar shots_S02.json --bible bible.json --cikti storyboard_S02_promptlar.json
    python storyboard.py pano shots_S02.json --gorseller kareler/ --cikti storyboard_S02.html --png

Görseller klasöründe <sahne>_<shot>.png|jpg (ör. S02_3.png) ya da shot_<NN>*.png|jpg
varsa panelde o görsel, yoksa kadraj şeması gösterilir. Görsel üretimi bu script'te
yapılmaz: promptlar çıktısı ComfyUI/Flux'a verilir, üretilen kareler buraya geri gelir.
Onaylanan kareler video üretiminde başlangıç karesi (image-to-video) ve 1. jüriye
referans olarak kullanılabilir.
"""
from __future__ import annotations

import argparse
import html
import json
import re
import subprocess
import sys
from pathlib import Path

KISALTMA = {
    "extreme wide shot": "EWS", "wide shot": "WS", "medium wide shot": "MWS", "medium shot": "MS",
    "medium close-up": "MCU", "close-up": "CU", "extreme close-up": "ECU", "insert": "INS",
    "over-the-shoulder": "OTS", "point of view": "POV", "medium": "MS", "wide": "WS",
}
# Kadraj şemasında figürün panel yüksekliğine oranı: plan büyüdükçe figür büyür.
FIGUR_ORANI = {"EWS": 0.12, "WS": 0.3, "MWS": 0.5, "MS": 0.75, "MCU": 1.1, "CU": 1.6, "ECU": 2.4,
               "INS": 0.0, "OTS": 0.9, "POV": 0.0}
NEGATIF = ("text, watermark, subtitles, logo, extra people, duplicate person, deformed hands, "
           "extra fingers, blurry face, cartoon, illustration, toddler, chibi, oversized head, big eyes, 3d render, "
           "cgi, anime, letters, captions, plastic skin, airbrushed skin, waxy face, smooth doll face, digital painting, "
           "concept art, video game render, unreal engine, oversaturated, glossy beauty retouch")
FOTO = ("Realism. Candid 35mm film photograph from a live-action movie set, shot on ARRI Alexa with a 50mm lens, "
        "natural skin texture with visible pores and fine imperfections, real fabric texture, subtle film grain, "
        "true-to-life motivated lighting, vertical 9:16, no on-screen text")
CHROME_YOLLARI = [
    r"C:\Program Files\Google\Chrome\Application\chrome.exe",
    r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
]


def _oku(yol: Path) -> dict:
    return json.loads(yol.read_text(encoding="utf-8"))


def _shots(veri: dict) -> list[dict]:
    return veri["shots"]


def _filtrele(veri: dict, numaralar: list[int] | None) -> dict:
    if not numaralar:
        return veri
    return {**veri, "shots": [s for s in veri["shots"] if s["shot"] in numaralar]}


def _bible_bul(bible: dict | None, anahtar: str, kimlik: str) -> dict | None:
    if not bible:
        return None
    return next((x for x in bible.get(anahtar, []) if x.get("id") == kimlik), None)


# ---------------------------------------------------------------- 1) prompt'lar

# Sahneye özel mekân tarifi (proje.json "sahne_mekani": {"S01": "..."}); bible mekânı geniş olduğunda
# (ör. bütün kulüp) karenin yanlış bölümde ya da dış mekânda çıkmasını önler. Watcher açılışta ayarlar.
SAHNE_MEKANI: dict[str, str] = {}


# Görüntü modeli (Qwen-Image) "close-up" gibi terimleri zayıf uyguluyor, karakter tarifiyle boydan çekiyor:
# her ölçeğe açık kadraj cümlesi (In His Shadows b01, 2026-11-29).
KADRAJ = {
    "extreme wide shot": "extreme wide shot, the figures small in the frame, the whole space visible",
    "wide shot": "wide shot showing the full body and the surrounding room",
    "medium wide shot": "medium wide shot framed from the knees up",
    "medium shot": "medium shot framed from the waist up",
    "medium close-up": "medium close-up framed from the chest up, the face large in frame",
    "close-up": "close-up of the face filling the frame, framed from the shoulders up",
    "extreme close-up": "extreme close-up of a single detail of the face filling the entire frame",
    "insert": "insert detail shot of the object filling the frame, no full person visible",
    "over-the-shoulder": "over-the-shoulder shot, the near person's shoulder and back of the head blurred in the foreground",
    "point of view": "point-of-view shot from the character's eyes",
}


YAKIN = {"medium shot", "medium close-up", "close-up", "extreme close-up", "insert", "over-the-shoulder"}
ALT_BEDEN = re.compile(r"very tall and |very tall, |tall and ", re.I)


def kare_promptu(sh: dict, bible: dict | None, uslup: str = "") -> tuple[dict, list[str]]:
    uyarilar = []
    kisi = len(sh.get("characters", []))
    sayi = {0: "", 1: ", exactly one person in the frame"}.get(kisi, f", exactly {kisi} people in the frame")
    parcalar = [f"{KADRAJ.get(sh['size'], sh['size'])}, {sh['angle']}{sayi}", sh["action"]]
    yakin = sh["size"] in YAKIN
    ozel = SAHNE_MEKANI.get(sh.get("scene", ""))
    if ozel:
        # Yakın planda eşya listesi modeli boydan çekime itiyor: mekânın ilk cümlesi + flu arka plan
        parcalar.append(f"Setting: {ozel.split(':')[0]}, the background softly out of focus" if yakin else f"Setting: {ozel}")
    for kid in sh.get("characters", []):
        c = _bible_bul(bible, "characters", kid)
        if c and c.get("visual"):
            gorunus = c["visual"]
            if yakin:  # belden aşağısı kadrajda yok: o cümleleri çıkar
                gorunus = ALT_BEDEN.sub("", gorunus)
                gorunus = re.sub(r",?\s*(black |dark )?(trousers|shoes|leather shoes|jeans|leggings|boots)[^,.;]*", "", gorunus)
            parcalar.append(f"{c.get('name', kid)}: {gorunus}")
        else:
            uyarilar.append(f"shot {sh['shot']}: '{kid}' için bible'da görsel tarif yok; karakter tutarlılığı garanti değil")
    l = _bible_bul(bible, "locations", sh.get("location", ""))
    if ozel:
        pass
    elif l and l.get("visual"):
        parcalar.append(f"Setting: {l['visual']}")
    elif sh.get("location"):
        uyarilar.append(f"shot {sh['shot']}: mekân '{sh['location']}' için bible'da görsel tarif yok")
    if sh.get("lighting"):
        parcalar.append(sh["lighting"])
    if uslup:  # üslup en sonda: sahne içeriğini bastırmasın; "fog" iç mekânda dış mekân çağırıyordu
        parcalar.append(uslup.replace("fog", "haze"))
    parcalar.append(FOTO)
    return {
        "sahne": sh.get("scene"),
        "shot": sh["shot"],
        "dosya_adi": f"{sh.get('scene', 'S')}_{sh['shot']}.png",
        "prompt": ". ".join(p.strip().rstrip(".") for p in parcalar if p),
        "negatif": NEGATIF,
        "genislik": 768,
        "yukseklik": 1344,
        "lora": sh.get("lora", []),
        "karakterler": sh.get("characters", []),
    }, uyarilar


def promptlari_uret(veri: dict, bible: dict | None, tur_ayarlari: dict | None = None) -> tuple[list[dict], list[str]]:
    uslup = {s["sahne_id"]: s.get("uslup_eki", "") for s in (tur_ayarlari or {}).get("sahneler", [])}
    sonuc, uyarilar = [], []
    for sh in _shots(veri):
        p, u = kare_promptu(sh, bible, uslup.get(sh.get("scene"), ""))
        sonuc.append(p)
        uyarilar += u
    # Aynı eksik tarif her planda tekrar etmesin: "shot N:" önekini atıp tekilleştir.
    tekil = dict.fromkeys(u.split(": ", 1)[1] for u in uyarilar)
    return sonuc, list(tekil)


# ---------------------------------------------------------------- 2) pano

def _gorsel_bul(klasor: Path | None, sh: dict) -> Path | None:
    if not klasor or not klasor.exists():
        return None
    adaylar = [f"{sh.get('scene')}_{sh['shot']}", f"shot_{sh['shot']:02d}", f"shot_{sh['shot']}"]
    for ad in adaylar:
        for uz in (".png", ".jpg", ".jpeg", ".webp"):
            eslesen = sorted(klasor.glob(f"{ad}{uz}")) or sorted(klasor.glob(f"{ad}_*{uz}"))
            if eslesen:
                return eslesen[-1]
    return None


def _kadraj_semasi(kisa: str, angle: str, movement: str) -> str:
    """Görsel yoksa: 9:16 kadraj içinde plan büyüklüğüne göre ölçeklenmiş figür silueti."""
    oran = FIGUR_ORANI.get(kisa, 0.75)
    if oran == 0:
        govde = '<rect x="30" y="70" width="30" height="20" rx="3" class="nesne"/>'
    elif kisa in ("CU", "ECU"):
        # Yakın planda gövde ölçeklenirse paneli kaplıyor; yalnızca büyük baş ve omuz başlangıcı.
        r = 30 if kisa == "CU" else 44
        govde = (f'<circle cx="45" cy="{78 - (10 if kisa == "ECU" else 0)}" r="{r}" class="figur"/>'
                 + ('<path d="M0 160 Q45 112 90 160 Z" class="figur"/>' if kisa == "CU" else ""))
    else:
        h = 160 * oran
        bas_r = h * 0.11
        ust = 160 - h * 0.92 + (30 if "low" in angle else -10 if "high" in angle else 10)
        govde = (f'<circle cx="45" cy="{ust + bas_r:.1f}" r="{bas_r:.1f}" class="figur"/>'
                 f'<path d="M{45 - h * 0.2:.1f} {160 + 10:.1f} L{45 - h * 0.16:.1f} {ust + bas_r * 2.3:.1f} '
                 f'Q45 {ust + bas_r * 1.8:.1f} {45 + h * 0.16:.1f} {ust + bas_r * 2.3:.1f} '
                 f'L{45 + h * 0.2:.1f} {160 + 10:.1f} Z" class="figur"/>')
    ok = ""
    if "push-in" in movement:
        ok = '<text x="45" y="20" class="hareket">→ ←</text>'
    elif "pull" in movement:
        ok = '<text x="45" y="20" class="hareket">← →</text>'
    elif "pan" in movement or "tracking" in movement:
        ok = '<text x="45" y="20" class="hareket">⟶</text>'
    elif "handheld" in movement:
        ok = '<text x="45" y="20" class="hareket">≈</text>'
    return (f'<svg viewBox="0 0 90 160" class="sema" preserveAspectRatio="xMidYMid slice">'
            f'<rect width="90" height="160" class="zemin"/>{govde}{ok}'
            f'<text x="45" y="150" class="kisa">{kisa}</text></svg>')


SAYFA = """<!doctype html><html lang="tr"><head><meta charset="utf-8">
<title>Storyboard {baslik}</title>
<style>
:root{{--zemin:#f4f2ec;--kart:#fff;--metin:#22221f;--soluk:#6b6a64;--cizgi:#d6d3c8;--vurgu:#0f6e56;--figur:#b4b2a9}}
@media (prefers-color-scheme:dark){{:root{{--zemin:#1b1b19;--kart:#262624;--metin:#ecebe6;--soluk:#a3a29b;--cizgi:#3b3b37;--vurgu:#5dcaa5;--figur:#5f5e5a}}}}
*{{box-sizing:border-box}} body{{margin:0;background:var(--zemin);color:var(--metin);font:14px/1.45 "Segoe UI",Arial,sans-serif;padding:24px}}
h1{{font-size:20px;font-weight:600;margin:0 0 4px}} .alt{{color:var(--soluk);margin:0 0 20px}}
.izgara{{display:grid;grid-template-columns:repeat(auto-fill,minmax(210px,1fr));gap:16px}}
.panel{{background:var(--kart);border:1px solid var(--cizgi);border-radius:10px;overflow:hidden;display:flex;flex-direction:column}}
.kare{{aspect-ratio:9/16;background:#111;display:flex;align-items:center;justify-content:center;position:relative}}
.kare img{{width:100%;height:100%;object-fit:cover}}
.rozet{{position:absolute;top:8px;left:8px;background:rgba(0,0,0,.65);color:#fff;font-size:12px;padding:2px 8px;border-radius:99px}}
.ls{{left:auto;right:8px;background:var(--vurgu)}}
.sema{{width:100%;height:100%}} .sema .zemin{{fill:#2c2c2a}} .sema .figur{{fill:var(--figur)}} .sema .nesne{{fill:#888780}}
.sema .kisa{{fill:#fff;font-size:14px;font-weight:600;text-anchor:middle}} .sema .hareket{{fill:#fac775;font-size:12px;text-anchor:middle}}
.govde{{padding:10px 12px;display:flex;flex-direction:column;gap:6px}}
.kamera{{font-size:12px;color:var(--soluk)}} .eylem{{font-size:13px}}
.diyalog{{font-size:13px;border-left:3px solid var(--vurgu);padding-left:8px}} .diyalog b{{font-weight:600}}
.sure{{font-size:12px;color:var(--soluk)}}
@media (max-width:480px){{body{{padding:16px}} .izgara{{grid-template-columns:1fr 1fr;gap:10px}}}}
</style></head><body>
<h1>Storyboard · {baslik}</h1>
<p class="alt">{ozet}</p>
<div class="izgara">{paneller}</div>
</body></html>"""


def pano_html(veri: dict, gorseller: Path | None, cikti: Path) -> tuple[str, int]:
    paneller = []
    gorselli = 0
    for sh in _shots(veri):
        kisa = KISALTMA.get(sh["size"], sh["size"][:3].upper())
        g = _gorsel_bul(gorseller, sh)
        if g:
            gorselli += 1
            try:
                src = g.resolve().relative_to(cikti.resolve().parent).as_posix()
            except ValueError:
                src = g.resolve().as_uri()
            kare = f'<img src="{html.escape(src)}" alt="Plan {sh["shot"]} anahtar karesi">'
        else:
            kare = _kadraj_semasi(kisa, sh.get("angle", ""), sh.get("movement", ""))
        d = sh.get("dialogue")
        diyalog = (f'<div class="diyalog"><b>{html.escape(str(d.get("speaker", "")))}</b> '
                   f'<i>({html.escape(d.get("ton", ""))})</i><br>“{html.escape(d["line"])}”</div>') if d and d.get("line") else ""
        ls = '<span class="rozet ls">lip-sync</span>' if sh.get("lip_sync") else ""
        zaman = (f'{sh["start_s"]:g}–{sh["end_s"]:g} sn · ' if "start_s" in sh else "") + f'{sh.get("duration_s", "?")} sn'
        paneller.append(
            f'<article class="panel"><div class="kare">{kare}'
            f'<span class="rozet">{html.escape(str(sh.get("scene", "")))} · {sh["shot"]}</span>{ls}</div>'
            f'<div class="govde"><div class="kamera">{html.escape(sh["size"])} · {html.escape(sh.get("angle", ""))} · '
            f'{html.escape(sh.get("movement", ""))}</div><div class="eylem">{html.escape(sh["action"])}</div>'
            f'{diyalog}<div class="sure">{zaman}</div></div></article>'
        )
    shots = _shots(veri)
    toplam = sum(s.get("duration_s", 0) for s in shots)
    baslik = f'{veri.get("dizi_id", "")} {veri.get("sahne_id", "")}'.strip() or veri.get("title", "bölüm")
    ozet = f"{len(shots)} plan · {toplam:g} sn · {gorselli} anahtar kare, {len(shots) - gorselli} kadraj şeması"
    return SAYFA.format(baslik=html.escape(baslik), ozet=ozet, paneller="".join(paneller)), gorselli


def png_yap(html_yolu: Path, png_yolu: Path, genislik: int = 1400, yukseklik: int = 2000) -> str | None:
    """PNG yazar; hata durumunda nedenini döndürür, başarıda None."""
    tarayici = next((p for p in CHROME_YOLLARI if Path(p).exists()), None)
    if not tarayici:
        return "Chrome/Edge bulunamadı"
    png_yolu = png_yolu.resolve()  # göreli yol verilirse Chrome başka klasöre yazar
    png_yolu.unlink(missing_ok=True)
    s = subprocess.run([tarayici, "--headless=new", "--disable-gpu", "--hide-scrollbars", "--force-device-scale-factor=1",
                        f"--window-size={genislik},{yukseklik}", f"--screenshot={png_yolu}",
                        html_yolu.resolve().as_uri()], capture_output=True, text=True, check=False)
    return None if png_yolu.exists() else f"Chrome PNG yazmadı (kod {s.returncode})"


# ---------------------------------------------------------------- CLI

def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Storyboard")
    alt = ap.add_subparsers(dest="komut", required=True)
    p1 = alt.add_parser("promptlar")
    p1.add_argument("shots", type=Path)
    p1.add_argument("--bible", type=Path)
    p1.add_argument("--tur", type=Path, help="tur_ayarlari.json: sahne üslubu kare prompt'una eklenir")
    p1.add_argument("--cikti", type=Path, required=True)
    p2 = alt.add_parser("pano")
    p2.add_argument("shots", type=Path)
    p2.add_argument("--gorseller", type=Path)
    p2.add_argument("--cikti", type=Path, required=True)
    p2.add_argument("--png", action="store_true")
    for p in (p1, p2):
        p.add_argument("--shot", type=int, nargs="+", help="Yalnızca bu plan numaraları")
    args = ap.parse_args(argv)

    try:
        veri = _filtrele(_oku(args.shots), args.shot)
        if args.komut == "promptlar":
            promptlar, uyarilar = promptlari_uret(veri, _oku(args.bible) if args.bible else None,
                                                  _oku(args.tur) if args.tur else None)
            args.cikti.write_text(json.dumps(promptlar, ensure_ascii=False, indent=2), encoding="utf-8")
            for u in uyarilar:
                print(f"UYARI  {u}")
            print(f"{len(promptlar)} kare prompt'u -> {args.cikti}")
            return 0
        sayfa, gorselli = pano_html(veri, args.gorseller, args.cikti)
        args.cikti.write_text(sayfa, encoding="utf-8")
        print(f"pano -> {args.cikti} ({gorselli}/{len(veri['shots'])} panelde görsel)")
        if args.png:
            png = args.cikti.with_suffix(".png")
            satir = -(-len(veri["shots"]) // 6)  # 1400 px genişlikte satırda ~6 panel
            hata = png_yap(args.cikti, png, yukseklik=140 + satir * 640)
            print(f"png -> {png}" if not hata else f"PNG yazılamadı: {hata}")
        return 0
    except (OSError, json.JSONDecodeError, KeyError) as e:
        print(f"hata: {e}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
