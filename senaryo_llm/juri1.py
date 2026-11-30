"""1. jüri: üretilmiş bir klibi plan tarifine ve bible'a göre puanlar.

Akış: klipten kare çıkar -> görüntü okuyan LLM'e dört jüri olarak puanlat ->
ağırlıklı puan, veto ve karar kodda hesaplanır (onay / yeniden_uret / insana).

Kullanım:
    # API çağırmadan: kareleri çıkar, prompt'u göster
    python juri1.py shots.json --shot 15 --video klip.mp4 --bible bible.json --kuru
    # Hazır bir cevapla (test ya da başka bir modelin çıktısı)
    python juri1.py shots.json --shot 15 --video klip.mp4 --bible bible.json --cevap cevap.json
    # Gerçek çağrı (ANTHROPIC_API_KEY ya da `ant auth login` gerekir)
    python juri1.py shots.json --shot 15 --video klip.mp4 --bible bible.json --deneme 2

    --shot birden çok numara alabilir (tek klipte birleştirilmiş planlar: --shot 1 2 3 4).
    --tur tur_ayarlari.json verilirse jüri ağırlıkları sahnenin türüne göre gelir.
    --ref C1=ref.png ile karakter referans görseli eklenebilir.

Pipeline içinden:
    from juri1 import degerlendir
Sonuçlar --sonuclar dosyasına (varsayılan juri1_sonuclar.jsonl) satır satır eklenir.
Çıkış kodu: 0 onay, 1 yeniden üret / insana, 2 girdi hatası.
"""
from __future__ import annotations

import argparse
import base64
import json
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path

import jsonschema

KLASOR = Path(__file__).parent
SISTEM = KLASOR / "juri1_sistem_prompt.md"
SEMA = KLASOR / "juri1_cevap.schema.json"

MODEL = "claude-opus-5-5"
EFOR = "high"
KARE_SAYISI = 4
ESIK = 8.0
VETO = 5
AZAMI_DENEME = 3
VARSAYILAN_AGIRLIK = {"karakter": 0.35, "mekan": 0.20, "hikaye": 0.25, "teknik": 0.20}
JURILER = ("karakter", "mekan", "hikaye", "teknik")


KARE_KLASORU = KLASOR / "juri1_kareler"


def _oku(yol: Path) -> str:
    return yol.read_text(encoding="utf-8")


def _kullanilan_sure(shots: list[dict]) -> float | None:
    sureler = [sh.get("duration_s") for sh in shots]
    return sum(sureler) if all(sureler) else None


# ---------------------------------------------------------------- kareler

def kareleri_cikar(video: Path, klasor: Path, adet: int = KARE_SAYISI,
                   kullanilan_sure: float | None = None) -> list[tuple[Path, float]]:
    """Klipten eşit aralıklı kareler.

    kullanilan_sure: kurguda klibin baştan ne kadarı kullanılacak (planların toplam süresi).
    kurgu.py klibi bu süreye kırptığı için jüri atılacak kısmı değerlendirmemeli.
    """
    sure = float(subprocess.run(
        ["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", str(video)],
        capture_output=True, text=True, check=True,
    ).stdout.strip())
    if kullanilan_sure:
        sure = min(sure, kullanilan_sure)
    klasor.mkdir(parents=True, exist_ok=True)
    kareler = []
    for i in range(adet):
        t = sure * (i + 0.5) / adet
        yol = klasor / f"{video.stem}_kare{i + 1}.jpg"
        subprocess.run(
            ["ffmpeg", "-y", "-v", "error", "-ss", f"{t:.3f}", "-i", str(video),
             "-frames:v", "1", "-vf", "scale=-2:768", "-q:v", "3", str(yol)],
            check=True,
        )
        kareler.append((yol, round(t, 2)))
    return kareler


# ---------------------------------------------------------------- prompt

def _bible_bul(bible: dict, anahtar: str, kimlik: str) -> dict | None:
    return next((x for x in bible.get(anahtar, []) if x.get("id") == kimlik), None)


def plan_metni(shots: list[dict], bible: dict) -> str:
    satirlar = []
    for sh in shots:
        satirlar += [
            f"## Plan {sh['shot']} ({sh.get('duration_s', '?')} sn)",
            f"Kadraj: {sh.get('size')}, {sh.get('angle')}, {sh.get('movement')}",
            f"Eylem: {sh['action']}",
        ]
        if sh.get("lighting"):
            satirlar.append(f"Işık: {sh['lighting']}")
        d = sh.get("dialogue")
        if d and d.get("line"):
            ls = "açık" if sh.get("lip_sync", True) else "kapalı"
            satirlar.append(f"Diyalog ({d.get('speaker')}, lip_sync {ls}): \"{d['line']}\"")
        satirlar.append("")
    karakterler = sorted({k for sh in shots for k in sh.get("characters", [])})
    satirlar.append("## Karakterler (bible)")
    for k in karakterler:
        c = _bible_bul(bible, "characters", k)
        satirlar.append(f"- {k} {c.get('name', '') if c else ''}: {c.get('visual', 'tarif yok') if c else 'bible kaydı yok'}")
    if not karakterler:
        satirlar.append("- Bu planda karakter yok.")
    konum = shots[0].get("location")
    l = _bible_bul(bible, "locations", konum)
    satirlar += ["", "## Mekân (bible)", f"- {konum} {l.get('name', '') if l else ''}: "
                 f"{l.get('visual', 'tarif yok') if l else 'bible kaydı yok'}"]
    return "\n".join(satirlar)


def _gorsel(yol: Path) -> dict:
    tur = "image/png" if yol.suffix.lower() == ".png" else "image/jpeg"
    return {"type": "image", "source": {"type": "base64", "media_type": tur,
                                         "data": base64.standard_b64encode(yol.read_bytes()).decode("ascii")}}


def mesaj_icerigi(metin: str, kareler: list[tuple[Path, float]], referanslar: dict[str, Path]) -> list[dict]:
    icerik: list[dict] = [{"type": "text", "text": metin}]
    for kid, yol in referanslar.items():
        icerik += [{"type": "text", "text": f"Referans görsel: {kid}"}, _gorsel(yol)]
    for i, (yol, t) in enumerate(kareler, 1):
        icerik += [{"type": "text", "text": f"Kare {i} ({t} sn)"}, _gorsel(yol)]
    icerik.append({"type": "text", "text": "Bu klibi dört jüri olarak puanla."})
    return icerik


# ---------------------------------------------------------------- model çağrısı

def _api_semasi(sema: dict) -> dict:
    """Yapılandırılmış çıktı için sadeleştirilmiş şema; tam doğrulama yerelde jsonschema ile yapılır."""
    atla = {"$schema", "$id", "title", "description", "minimum", "maximum", "minLength"}
    if isinstance(sema, dict):
        return {k: _api_semasi(v) for k, v in sema.items() if k not in atla}
    if isinstance(sema, list):
        return [_api_semasi(x) for x in sema]
    return sema


def openai_uyumlu_sor(metin: str, kareler: list[tuple[Path, float]], referanslar: dict[str, Path],
                      saglayici: str = "deepseek") -> tuple[dict, dict]:
    """Kimi gibi OpenAI uyumlu, görsel okuyan bir modelle puanlatır (llm.py üzerinden).

    Yapılandırılmış çıktı garantisi yok: şema sistem prompt'una eklenir, cevap yerelde
    doğrulanır, şemaya uymazsa hatalarla birlikte bir kez daha sorulur.
    """
    from llm import sor_json

    sistem = (_oku(SISTEM) + "\n\n# Çıktı şeması\n\n" + _oku(SEMA).strip()
              + "\n\nYalnızca bu şemaya uyan tek bir JSON nesnesi döndür; açıklama ya da kod bloğu yok.")
    gorseller = list(referanslar.values()) + [p for p, _ in kareler]
    sira = [f"referans görsel ({k})" for k in referanslar] + [f"kare {i} ({t} sn)" for i, (_, t) in enumerate(kareler, 1)]
    user = metin + "\n\nGörseller bu sırayla ekli: " + "; ".join(sira) + ".\n\nBu klibi dört jüri olarak puanla."

    cevap, bilgi = sor_json(sistem, user, saglayici, gorseller=gorseller)
    hatalar = cevabi_dogrula(cevap)
    if hatalar:
        duzeltme = (user + "\n\nÖnceki cevabın şemaya uymadı:\n- " + "\n- ".join(hatalar)
                    + "\n\nÖnceki cevap:\n" + json.dumps(cevap, ensure_ascii=False) + "\n\nŞemaya uyan cevabı yeniden ver.")
        cevap, bilgi2 = sor_json(sistem, duzeltme, saglayici, gorseller=gorseller)
        bilgi = {**bilgi2, "sure_sn": bilgi["sure_sn"] + bilgi2["sure_sn"], "duzeltme_turu": True}
    return cevap, bilgi


def modele_sor(icerik: list[dict], model: str = MODEL, efor: str = EFOR) -> dict:
    import anthropic

    client = anthropic.Anthropic()
    yanit = client.beta.messages.create(
        model=model,
        max_tokens=16000,
        betas=["server-side-fallback-2026-07-01"],
        fallbacks="default",
        system=_oku(SISTEM),
        output_config={"effort": efor, "format": {"type": "json_schema", "schema": _api_semasi(json.loads(_oku(SEMA)))}},
        messages=[{"role": "user", "content": icerik}],
    )
    if yanit.stop_reason == "refusal":
        raise RuntimeError(f"model reddetti: {getattr(yanit.stop_details, 'category', None)}")
    if yanit.stop_reason == "max_tokens":
        raise RuntimeError("cevap max_tokens'ta kesildi")
    return json.loads(next(b.text for b in yanit.content if b.type == "text"))


# ---------------------------------------------------------------- karar

def cevabi_dogrula(cevap: dict) -> list[str]:
    sema = json.loads(_oku(SEMA))
    return [f"{'/'.join(map(str, e.path)) or '(kök)'}: {e.message}"
            for e in jsonschema.Draft202012Validator(sema).iter_errors(cevap)]


def karar(cevap: dict, agirliklar: dict, deneme: int = 1) -> dict:
    puanlar = {j: cevap["puanlar"][j]["puan"] for j in JURILER}
    gecerli = {j: p for j, p in puanlar.items() if p is not None}
    if not gecerli:
        return {"agirlikli_puan": None, "karar": "insana", "veto": [], "gerekce": "hiçbir jüri puan vermedi"}
    top_agirlik = sum(agirliklar[j] for j in gecerli)
    agirlikli = round(sum(agirliklar[j] * p for j, p in gecerli.items()) / top_agirlik, 2)
    veto = [j for j, p in gecerli.items() if p < VETO]

    if agirlikli >= ESIK and not veto:
        sonuc, neden = "onay", f"puan {agirlikli} ≥ {ESIK}, veto yok"
    elif deneme >= AZAMI_DENEME:
        sonuc, neden = "insana", f"{deneme}. denemede de geçmedi"
    else:
        neden = f"puan {agirlikli}" + (f", veto: {', '.join(veto)}" if veto else f" < {ESIK}")
        sonuc = "yeniden_uret"
    return {
        "agirlikli_puan": agirlikli,
        "karar": sonuc,
        "veto": veto,
        "gerekce": neden,
        "kullanilan_agirliklar": {j: round(agirliklar[j] / top_agirlik, 2) for j in gecerli},
        "geri_bildirim": cevap["duzeltme_onerisi"] if sonuc == "yeniden_uret" else "",
    }


def agirliklari_bul(tur_ayarlari: dict | None, sahne_id) -> tuple[dict, str]:
    if tur_ayarlari:
        for s in tur_ayarlari.get("sahneler", []):
            if s["sahne_id"] == sahne_id:
                return s["juri1_agirliklari"], f"tür ayarı ({s['baskin_tur']})"
    return VARSAYILAN_AGIRLIK, "varsayılan"


def degerlendir(shots: list[dict], bible: dict, video: Path, *, tur_ayarlari: dict | None = None,
                referanslar: dict[str, Path] | None = None, deneme: int = 1,
                cevap: dict | None = None, kare_klasoru: Path | None = None,
                saglayici: str = "deepseek") -> dict:
    kareler = kareleri_cikar(video, kare_klasoru or KARE_KLASORU,
                             kullanilan_sure=_kullanilan_sure(shots))
    model_bilgi = {"saglayici": "hazır cevap"}
    if cevap is None:
        metin = plan_metni(shots, bible)
        if saglayici == "anthropic":
            cevap = modele_sor(mesaj_icerigi(metin, kareler, referanslar or {}))
            model_bilgi = {"saglayici": "anthropic", "model": MODEL}
        else:
            cevap, model_bilgi = openai_uyumlu_sor(metin, kareler, referanslar or {}, saglayici)
    hatalar = cevabi_dogrula(cevap)
    if hatalar:
        raise ValueError("jüri cevabı şemaya uymuyor: " + "; ".join(hatalar))
    agirliklar, kaynak = agirliklari_bul(tur_ayarlari, shots[0].get("scene"))
    k = karar(cevap, agirliklar, deneme)
    return {
        "zaman": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "video": str(video),
        "shotlar": [sh["shot"] for sh in shots],
        "deneme": deneme,
        "agirlik_kaynagi": kaynak,
        "model_bilgi": model_bilgi,
        "kareler": [str(p) for p, _ in kareler],
        "cevap": cevap,
        **k,
    }


# ---------------------------------------------------------------- CLI

def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="1. jüri: klip tutarlılık puanlaması")
    ap.add_argument("shots", type=Path, help="Shot listesi (bolum1.json biçimi ya da shots_SXX.json)")
    ap.add_argument("--shot", type=int, nargs="+", required=True)
    ap.add_argument("--video", type=Path, required=True)
    ap.add_argument("--bible", type=Path, required=True)
    ap.add_argument("--tur", type=Path)
    ap.add_argument("--ref", action="append", default=[], help="KARAKTER_ID=gorsel.png")
    ap.add_argument("--deneme", type=int, default=1)
    ap.add_argument("--saglayici", default="deepseek", choices=["deepseek", "kimi", "anthropic"],
                    help="deepseek: DEEPSEEK_API_KEY (deepseek-flash); kimi: MOONSHOT_API_KEY (kimi-k3.1-pro); anthropic: claude-opus-5-5")
    ap.add_argument("--kuru", action="store_true", help="API çağırma; kareleri çıkar ve prompt'u göster")
    ap.add_argument("--cevap", type=Path, help="Modelin yerine bu JSON cevabı kullan")
    ap.add_argument("--sonuclar", type=Path, default=KLASOR / "juri1_sonuclar.jsonl")
    args = ap.parse_args(argv)

    try:
        tum = json.loads(_oku(args.shots))["shots"]
        shots = [sh for sh in tum if sh["shot"] in args.shot]
        if len(shots) != len(args.shot):
            raise ValueError(f"shot bulunamadı: {sorted(set(args.shot) - {s['shot'] for s in shots})}")
        bible = json.loads(_oku(args.bible))
        tur = json.loads(_oku(args.tur)) if args.tur else None
        refler = {r.split("=", 1)[0]: Path(r.split("=", 1)[1]) for r in args.ref}
        if not args.video.exists():
            raise ValueError(f"video yok: {args.video}")
    except (OSError, json.JSONDecodeError, ValueError, KeyError) as e:
        print(f"girdi hatası: {e}", file=sys.stderr)
        return 2

    if args.kuru:
        kareler = kareleri_cikar(args.video, KARE_KLASORU, kullanilan_sure=_kullanilan_sure(shots))
        print("===== SYSTEM =====\n" + _oku(SISTEM) + "\n===== USER (metin) =====\n" + plan_metni(shots, bible))
        print("\n===== GÖRSELLER =====")
        for k, y in refler.items():
            print(f"referans {k}: {y}")
        for i, (y, t) in enumerate(kareler, 1):
            print(f"kare {i} ({t} sn): {y}")
        return 0

    try:
        cevap = json.loads(_oku(args.cevap)) if args.cevap else None
        sonuc = degerlendir(shots, bible, args.video, tur_ayarlari=tur, referanslar=refler,
                            deneme=args.deneme, cevap=cevap, saglayici=args.saglayici)
    except Exception as e:  # ağ/API hataları dahil; nedenini yazıp girdi hatası koduyla çık
        print(f"hata: {e}", file=sys.stderr)
        return 2

    for j in JURILER:
        p = sonuc["cevap"]["puanlar"][j]
        print(f"{j:<9} {'-' if p['puan'] is None else p['puan']:>2}  {p['gerekce']}")
    mb = sonuc["model_bilgi"]
    if mb.get("sure_sn"):
        print(f"\nmodel: {mb['model']} | {mb['sure_sn']} sn | girdi {mb['girdi_token']}, çıktı {mb['cikti_token']}"
              + (" | şema düzeltme turu yapıldı" if mb.get("duzeltme_turu") else ""))
    print(f"\nağırlıklar ({sonuc['agirlik_kaynagi']}): {sonuc['kullanilan_agirliklar']}")
    print(f"ağırlıklı puan: {sonuc['agirlikli_puan']}  veto: {sonuc['veto'] or 'yok'}")
    print(f"KARAR: {sonuc['karar'].upper()}  ({sonuc['gerekce']})")
    if sonuc["geri_bildirim"]:
        print(f"yeniden üretim notu: {sonuc['geri_bildirim']}")
    with args.sonuclar.open("a", encoding="utf-8") as f:
        f.write(json.dumps(sonuc, ensure_ascii=False) + "\n")
    return 0 if sonuc["karar"] == "onay" else 1


if __name__ == "__main__":
    sys.exit(main())
