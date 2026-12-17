"""Multishot prompt'lar: ardışık 3-4 planı tek bir 8-12 sn'lik LTX üretimine (T2V) toplar.

Neden: "Zoraki Evlilik" (v5 → elle yazılmış multishot prompt → T2V, 10-12 sn klip) kasagi_v3'ün tek plan / tek kare / I2V
hattından belirgin daha iyi çıktı. LTX birkaç çekimi tek üretimde yaptığında yüz, set ve ışık klip içinde kendiliğinden
tutarlı kalıyor ve kesmeler doğal oluyor. Bu modül plan listesinden aynı biçimde prompt üretir:

    <ölçek/kamera/ışık cümlesi>: <karakter kısa tarifi> <eylem>. A hard cut transitions to <ölçek/kamera>: <eylem>. ...
    Audio: <ortam sesi>.

Karakter tarifi ilk geçtiği yerde kısa ve doğal verilir, sonra adıyla anılır (eylem metni zaten ad kullanıyor).
Replik metni prompt'a girmez (seslendirme.py Türkçe TTS ile basar); konuşan kişi "speaks" ile işaretlenir.
"""
from __future__ import annotations

import argparse
import json
import re
from pathlib import Path

import sureklilik

AZAMI_GRUP_SN = 12.0
ASGARI_GRUP_SN = 6.0
AZAMI_PLAN_GRUPTA = 4
KISA_TARIF_KELIME = 16
AZAMI_SES = 5
AZAMI_PROMPT_KELIME = 250
# Yalnız aynı kurulumun planları tek klipte (ayarlar: multishot_ayni_kurulum). Kaşağı v3 b01: çok planlı 14 klibin 12'sinde
# LTX planlanan sert kesmeleri yapmadı; farklı kişili/içerikli planlar tek plana sıkıştı (grup 10: Dadaruh'un Tosun'u
# suya götürdüğü plan hiç görünmedi, kurgu ise sessiz klibi üç "plana" bölüp altyazıları üstüne dizdi).
AYNI_KURULUM = True
TEK_BASINA = {"insert", "point of view"}


def uyumlu(planlar: list[dict]) -> bool:
    """Planlar tek üretimde çekilebilecek aynı kurulum mu: aynı sahne, kadrajdakiler en çok iki kişi ve her plan
    öncekilerde zaten görünen kişileri gösterir (yeni giren kişi yeni klip açar); insert / bakış açısı planı tek başına
    üretilir. Kişisiz (mekân/nesne) planlar yalnız kişisizlerle toplanır."""
    if not AYNI_KURULUM or len(planlar) < 2:
        return True
    if len({p.get("scene") for p in planlar}) > 1 or any(p.get("size") in TEK_BASINA for p in planlar):
        return False
    kumeler = [set(p.get("characters") or []) for p in planlar]
    if any(not k for k in kumeler):
        return all(not k for k in kumeler)
    birlesim: set[str] = set()
    for i, k in enumerate(kumeler):
        if i and not k <= birlesim:
            return False
        birlesim |= k
    # Aynı an ya da konuşma: ardışık iki plan ya aynı senaryo satırını (aynı anın iki açısı) paylaşır ya da biri
    # replik taşır. Repliksiz, farklı satırlardaki eylemler (ara, kapıyı it, odaya gir, sandığı aç) ayrı klip olur:
    # Kaşağı b01 grup 13'te bu dört eylem tek bir geniş plana sıkıştı.
    for a, b in zip(planlar, planlar[1:]):
        ortak = set(a.get("kaynak_satirlar") or []) & set(b.get("kaynak_satirlar") or [])
        if not ortak and not (a.get("dialogue") or b.get("dialogue")):
            return False
    return len(birlesim) <= 2


def duzen_bul(duzen: dict[str, str] | None, sahne: str, shot: int) -> str | None:
    """Grubun sahne düzeni: 'S01#13' gibi plan anahtarlarından bu plana kadarki en yakın (grup başı) kayıt; yoksa
    sahne geneli ('S01'). Durum sahne içinde değişir (çocuk ata biner, kaşağı el değiştirir): düzen grup başına tutulur."""
    if not duzen:
        return None
    en_iyi = None
    for k, v in duzen.items():
        ad, _, no = k.partition("#")
        if ad == sahne and no.isdigit() and int(no) <= shot and (en_iyi is None or int(no) > en_iyi[0]):
            en_iyi = (int(no), v)
    return en_iyi[1] if en_iyi else duzen.get(sahne)


def gruplar(shots: list[dict], azami_sn: float = AZAMI_GRUP_SN, azami_plan: int = AZAMI_PLAN_GRUPTA) -> list[list[dict]]:
    """Aynı sahnedeki ardışık planlar toplam süre azami_sn'yi aşmayacak biçimde gruplanır."""
    cikis: list[list[dict]] = []
    simdiki: list[dict] = []
    toplam = 0.0
    for s in shots:
        d = float(s["duration_s"])
        kurulum_degisti = bool(simdiki) and not uyumlu(simdiki + [s])
        yeni_grup = simdiki and (s.get("scene") != simdiki[-1].get("scene") or toplam + d > azami_sn
                                 or len(simdiki) >= azami_plan or kurulum_degisti)
        if yeni_grup:
            tasi: list[dict] = []
            # Konuşma sürerken grup bölünmez: iki ardışık diyalog planı arasındaki kesim, grubun sonundaki diyalog
            # planlarını yeni gruba taşıyarak konuşma başına çekilir (aynı üretimde mesafe ve yerleşim tutar)
            if (s.get("dialogue") and simdiki[-1].get("dialogue") and s.get("scene") == simdiki[-1].get("scene")
                    and not kurulum_degisti):
                while len(simdiki) > 1 and simdiki[-1].get("dialogue"):
                    tasi.insert(0, simdiki.pop())
                if not simdiki or len(tasi) > azami_plan - 1 or not uyumlu(tasi + [s]):
                    simdiki, tasi = simdiki + tasi, []
            cikis.append(simdiki)
            simdiki = tasi
            toplam = sum(float(x["duration_s"]) for x in simdiki)
        simdiki.append(s)
        toplam += d
    if simdiki:
        cikis.append(simdiki)
    return _tekleri_birlestir(cikis, azami_sn, azami_plan)


def _tekleri_birlestir(cikis: list[list[dict]], azami_sn: float, azami_plan: int) -> list[list[dict]]:
    """Tek planlık gruplar (kısa, bağlamsız klip) aynı sahnedeki komşusuyla, sınırlar elverirse birleştirilir."""
    i = 0
    while i < len(cikis):
        g = cikis[i]
        if len(g) == 1:
            sure = lambda x: sum(float(s["duration_s"]) for s in x)  # noqa: E731
            sol = cikis[i - 1] if i > 0 else None
            sag = cikis[i + 1] if i + 1 < len(cikis) else None
            for komsu, once in ((sag, False), (sol, True)):
                if (komsu and komsu[0].get("scene") == g[0].get("scene") and len(komsu) + 1 <= azami_plan
                        and sure(komsu) + sure(g) <= azami_sn and uyumlu(komsu + g if once else g + komsu)):
                    if once:
                        komsu.extend(g)
                        cikis.pop(i)
                        i -= 1
                    else:
                        komsu[:0] = g
                        cikis.pop(i)
                    break
            else:
                i += 1
                continue
            continue
        i += 1
    return cikis


def _gorunum(sh: dict) -> tuple[str, str]:
    """Planın (ölçek, açı) çifti; konuşmada geniş planlar prompt'ta orta plana yükseltildiği için aynı kuralla."""
    size = "medium shot" if sh.get("dialogue") and sh["size"] in GENIS else sh["size"]
    return size, sh["angle"]


def devam_uyar(son_plan: dict, ilk_plan: dict) -> bool:
    """Önceki grubun son karesi, aynı sahnede ve aynı karakterler görünüyorsa (en az biri ortaksa) ilk kare olur.
    Ölçek/açı eşitliği aranmaz (çok katıydı: 9 gruptan 1'i uydu); donukluğu ilk karenin düşük gücü (multishot_devam_gucu)
    azaltır."""
    son, ilk = set(son_plan.get("characters", [])), set(ilk_plan.get("characters", []))
    return bool(son & ilk) or not (son or ilk)


def kisa_tarif(visual: str, kelime: int = KISA_TARIF_KELIME) -> str:
    """Bible'daki uzun görünüş tarifinin ilk cümlesinden kısa, doğal bir tarif (kıyafet envanteri atılır)."""
    ilk = re.split(r"(?<=[.;])\s", visual.strip())[0].rstrip(".;")
    ilk = re.split(r",\s*(?:wearing|dressed|in an?|with (?:his|her|their) (?:hands|knees))\b", ilk, maxsplit=1, flags=re.I)[0]
    ilk = ilk[0].lower() + ilk[1:] if ilk else ilk
    kelimeler = ilk.split()
    if len(kelimeler) <= kelime:
        return " ".join(kelimeler).rstrip(",")
    kes = " ".join(kelimeler[:kelime])
    if "," in kes:  # cümle ortasında kesme: son virgülde bırak
        kes = kes.rsplit(",", 1)[0]
    return kes.rstrip(",")


def _ad(karakter: dict) -> str:
    """Prompt İngilizce: Türkçe harfli adlar ('Anlatıcı') yerine kısa genel tanım."""
    return karakter["name"] if karakter["name"].isascii() else "the child"


GENIS = {"extreme wide shot", "wide shot"}


def _olcek(sh: dict) -> str:
    if sh.get("dialogue") and sh["size"] in GENIS:  # konuşma sırasında çok geniş plan mesafe algısını bozuyor
        sh = dict(sh, size="medium shot")
    kamera = sh["movement"] if sh["movement"] != "static" else "static"
    return f"{sh['size']} at {sh['angle']}, {kamera}"


def _eylem(sh: dict, ceviri: dict[str, str] | None = None) -> str:
    e = sh["action"].strip().rstrip(".")
    d = sh.get("dialogue") or {}
    ad = d.get("speaker_ad", "the speaker")
    en = (ceviri or {}).get((d.get("line") or "").strip())
    if d.get("line") and en:  # LTX İngilizce tırnaklı repliği söyler (Zoraki hattı); altyazı Türkçe kalır
        e += (f"; {ad} says in English \"{en}\"" if sh.get("lip_sync")
              else f"; a voice off-screen says in English \"{en}\"")
    elif d.get("line") and sh.get("lip_sync"):
        e += f"; {ad} speaks, lips moving clearly"
    vo = (sh.get("voiceover") or "").strip()
    if vo and (ceviri or {}).get(vo) and (ceviri or {}).get(vo) != en:
        e += f"; a calm narrator's voice says in English \"{ceviri[vo]}\""
    return e


def prompt_olustur(grup: list[dict], bible: dict, mekan_ozeti: str | None = None,
                   ceviri: dict[str, str] | None = None, duzen: dict[str, str] | None = None) -> str:
    kar = {c["id"]: c for c in bible.get("characters", [])}
    adlar = {k: _ad(c) for k, c in kar.items()}
    tanitildi: set[str] = set()
    parcalar = []
    for i, sh in enumerate(grup):
        ad = {k: _ad(kar[k]) for k in sh.get("characters", []) if k in kar}
        d = sh.get("dialogue")
        if d:
            sh = dict(sh, dialogue=dict(d, speaker_ad=ad.get(d["speaker"], d["speaker"])))
        tarifler = []
        for k in sh.get("characters", []):
            if k in kar and k not in tanitildi:
                tanitildi.add(k)
                tarifler.append(f"{_ad(kar[k])} is {kisa_tarif(kar[k]['visual'])}")
        on = (". ".join(tarifler) + ". ") if tarifler else ""
        giris = _olcek(sh)
        yon = sureklilik.yon_cumlesi(sh.get("ekran_yonu") or {}, adlar)
        eylem = _eylem(sh, ceviri) + (f"; {yon}" if yon else "")
        if i == 0:
            isik = sh.get("lighting", "").strip().rstrip(".")
            mekan = f" in {mekan_ozeti}" if mekan_ozeti else ""
            parcalar.append(f"{giris.capitalize()}, {isik}{mekan}: {on}{eylem}")
        else:
            parcalar.append(f"A hard cut transitions to a {giris}: {on}{eylem}")
    parcalar_ses = [p.strip() for s in grup for p in re.split(r"[,;]", s.get("audio", "")) if p.strip()
                    and not re.search(r"\b(voice|voices|speech|speaks?|speaking|says?|talk\w*|whisper\w*|murmur\w*|shout\w*|call\w*|cry|cries|crying|laugh\w*|sing\w*)\b", p, re.I)]
    sesler = ", ".join(list(dict.fromkeys(parcalar_ses))[:AZAMI_SES])
    # Kimsenin olmadığı planda sahne düzeni kişileri anlatır ve LTX yabancılar çizer (Kaşağı b01 grup 12)
    sabit = duzen_bul(duzen, grup[0].get("scene") or "", grup[0]["shot"]) if any(s.get("characters") for s in grup) else None
    baslik = "Vertical 9:16 portrait framing." + (f" Staging at the start of this clip: {sabit.rstrip('.')}." if sabit else "")
    metin = baslik + " " + ". ".join(p.rstrip(".") for p in parcalar) + "."
    if sesler:
        metin += f" Audio: {sesler}."
    return duzelt(metin, [kar[k] for sh in grup for k in sh.get("characters", []) if k in kar])


def duzelt(metin: str, karakterler: list[dict]) -> str:
    """Shot list metnindeki tutarsızlıklar: cinsiyet zamiri ve 'the narrator' / 'the child' karışıklığı."""
    gorunus = " ".join(k.get("visual", "") for k in karakterler).lower()
    erkek = re.search(r"\b(boy|man|male|stableman|father)\b", gorunus)
    kadin = re.search(r"\b(girl|woman|female|mother|lady)\b", gorunus)
    if erkek and not kadin:
        metin = re.sub(r"\bher\b", "his", metin)
        metin = re.sub(r"\bHer\b", "His", metin)
        metin = re.sub(r"\bshe\b", "he", metin)
        metin = re.sub(r"\bShe\b", "He", metin)
    if any(not k["name"].isascii() for k in karakterler):
        metin = re.sub(r"\b([Tt])he narrator\b", lambda m: f"{m.group(1)}he child", metin)
    metin = metin.replace("kaşağı", "curry comb").replace("Kaşağı", "Curry comb")
    # ".," ve ".." düzeltmesi yalnız tırnak dışında: replikteki "..." (duraksama) bozulmasın
    parcalar = re.split(r'("[^"]*")', metin)
    return "".join(p if p.startswith('"') else re.sub(r"[,.]\s*[,.]", ".", p).replace(" .", ".") for p in parcalar)


def olustur(bolum: dict, bible: dict, mekan_ozeti: str | None = None, ceviri: dict[str, str] | None = None,
            duzen: dict[str, str] | None = None) -> list[dict]:
    cikis = []
    gr: list[list[dict]] = []
    for g in gruplar(bolum["shots"]):  # prompt çok uzarsa grup, sınıra sığan en uzun öneklere bölünür
        parca: list[dict] = []
        for sh in g:
            if parca and len(prompt_olustur(parca + [sh], bible, mekan_ozeti, ceviri, duzen).split()) > AZAMI_PROMPT_KELIME:
                gr.append(parca)
                parca = []
            parca.append(sh)
        gr.append(parca)
    for i, g in enumerate(gr, 1):
        cikis.append({"grup": i, "shots": [s["shot"] for s in g], "scene": g[0].get("scene"),
                      "ilk_plan": g[0], "son_plan": g[-1], "planlar": g,
                      "sure_s": round(sum(float(s["duration_s"]) for s in g), 1),
                      "prompt": prompt_olustur(g, bible, mekan_ozeti, ceviri, duzen)})
    return cikis


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Plan listesinden multishot LTX prompt'ları üret")
    ap.add_argument("shots", type=Path, help="bolum_shots.json")
    ap.add_argument("--bible", type=Path, required=True)
    ap.add_argument("--ilk", type=int, help="yalnızca ilk N plan (deneme)")
    ap.add_argument("--cikti", type=Path, required=True)
    a = ap.parse_args(argv)
    bolum = json.loads(a.shots.read_text(encoding="utf-8"))
    if a.ilk:
        bolum = dict(bolum, shots=bolum["shots"][:a.ilk])
    sonuc = olustur(bolum, json.loads(a.bible.read_text(encoding="utf-8")))
    a.cikti.write_text(json.dumps(sonuc, ensure_ascii=False, indent=2), encoding="utf-8")
    for g in sonuc:
        print(f"grup {g['grup']}: planlar {g['shots']} ({g['sure_s']} sn)\n  {g['prompt']}\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
