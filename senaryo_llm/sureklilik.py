"""Süreklilik katmanı: shot listesini izleyicinin takip edebileceği bir film diline oturtan kural katmanı.

Sorun (Kaşağı v3 b01, Murat 2026-12-17: "arka arkaya rastgele klipler, izleyici ne olduğunu anlamıyor"):
- Sahneler kurulum planı olmadan açılıyordu (S02 orta plan, S03 kaşağı insert'iyle başlıyor): izleyici nerede
  olduğunu bilmiyor. Kamera kararlarını veren script2shot v5 iskeleti film kesme hızında rastgele açı seçiyor
  (S01'de 20 planın 13'ü low/high/top-down); açı her planda zıplayınca kesmeler "başka bir klip" gibi duruyor.
- Ekran yönü yoktu: aynı iki kişi bir planda solda, ötekinde sağda (180 derece kuralı), tek kişilik planda
  bakış yönü belirsiz; karşılıklı konuşmada kim kime bakıyor anlaşılmıyor.
- Karakter sahneye girmeden kadraja yazılıyordu (S03 plan 7: Dadaruh, 14. satırda gelmeden yalak başında).
- Planlar senaryo sırasını iç içe geçirebiliyordu (S01 plan 13 [16,18] → plan 14 [17]: kuyruğa uzanma,
  sorudan önce görünüyor).

Bu modül LLM cevabına (şemaya uygun alanlar üzerinde) uygulanır, doğrulamadan önce:
    uygula(cevap, sahne, onceki_sahne)  -> değişiklik notları
Doğrulamaya ek kontroller:
    dogrula(cevap, sahne)              -> hatalar
Video aşaması için ekran yönü (eksen):
    eksen_ata(shots, sahne)            -> {karakter_id: "left"|"right"}
    yon_cumlesi(sh, eksen, adlar)      -> "Dadaruh stays on the right side of the frame, ..." (İngilizce)
"""
from __future__ import annotations

import re
from collections import Counter

GENIS = {"extreme wide shot", "wide shot", "medium wide shot"}
YAKIN = {"medium close-up", "close-up", "extreme close-up", "insert"}
# Açısı serbest planlar: nesne ayrıntısı ve bakış açısı planında sert açı anlatımın parçasıdır
ACI_SERBEST = {"insert", "point of view", "extreme close-up"}
# Sert açılar yumuşatılır: açı bir anlam taşımıyorsa her kesmede zıplayan kamera, izleyiciye "başka klip" gibi gelir
ACI_YUMUSAT = {"low angle": "slight low angle", "high angle": "slight high angle",
               "top-down": "eye level", "floor level": "eye level"}
# Kurulum planında hızlı/sarsak hareket mekânı okutmaz
KURULUM_HAREKET = {"whip pan": "slow pan", "handheld": "static", "rack focus": "static", "slow motion": "static"}
# Senaryoda olmayan zaman atlaması (Kaşağı S01 plan 20: "Days later" uydurulmuş)
ZAMAN_ATLAMA = re.compile(
    r"\b(days? later|weeks? later|months? later|years? later|hours? later|moments? later|later that|the next (?:day|morning|"
    r"night|evening)|next morning|meanwhile|some time later|time passes)\b", re.I)
SENARYO_ZAMAN = re.compile(r"\b(sonra|ertesi|ertesi gün|günler|saatler|haftalar|aylar|yıllar|o sırada|bu arada|akşam|sabah|gece)\b",
                           re.I)
YAN = {"left": "left", "right": "right"}
KARSI = {"left": "right", "right": "left"}


# ---------------------------------------------------------------- yardımcılar

def satir_haritasi(sahne: dict) -> dict[int, dict]:
    return {s["satir_no"]: s for s in sahne.get("satirlar", [])}


def satir_kisileri(s: dict) -> list[str]:
    if s.get("tip") == "aksiyon":
        return list(s.get("karakter_idler", []))
    if s.get("tip") == "diyalog" and s.get("ses_kaynagi", "ekranda") == "ekranda":
        return [s["karakter_id"]]
    return []


def ilk_gorunus(sahne: dict) -> dict[str, int]:
    """Her karakterin sahnede ilk göründüğü (aksiyonda adı geçtiği ya da ekranda konuştuğu) satır."""
    ilk: dict[str, int] = {}
    for s in sorted(sahne.get("satirlar", []), key=lambda x: x["satir_no"]):
        for k in satir_kisileri(s):
            ilk.setdefault(k, s["satir_no"])
    return ilk


def kurulum_gerekli(sahne: dict, onceki_sahne: dict | None) -> bool:
    """Sahne yeni bir yerde ya da zamanda açılıyorsa ilk plan kurulum planıdır. Aynı mekân ve zamanda kesintisiz
    süren bir sahne (önceki sahnenin devamı) sıkı bir planla açılabilir."""
    if not onceki_sahne:
        return True
    a, b = onceki_sahne.get("baslik_satiri", {}), sahne.get("baslik_satiri", {})
    return (a.get("mekan_id"), a.get("zaman"), a.get("ic_dis")) != (b.get("mekan_id"), b.get("zaman"), b.get("ic_dis"))


# ---------------------------------------------------------------- 1) kural katmanı

def uygula(cevap: dict, sahne: dict, onceki_sahne: dict | None = None) -> list[str]:
    """Şemaya uygun alanları (size/angle/movement/characters/lip_sync) süreklilik kurallarına göre düzeltir (yerinde).
    Dönen: yapılan değişikliklerin notları (eskalasyon/günlük için)."""
    shots = cevap.get("shots") or []
    notlar: list[str] = []
    if not shots:
        return notlar
    ilk = ilk_gorunus(sahne)
    satirlar = satir_haritasi(sahne)

    # a) Kurulum planı: izleyici önce yeri ve kimin orada olduğunu görür
    if kurulum_gerekli(sahne, onceki_sahne):
        sh = shots[0]
        if sh.get("size") not in GENIS:
            eski = sh.get("size")
            if sh.get("dialogue") and sh.get("lip_sync"):
                # Replikle açılan sahne: konuşma geniş planda ekran dışı duyulur (dudak senkronu geniş planda okunmaz)
                sh["size"], sh["lip_sync"] = "medium wide shot", False
            else:
                sh["size"] = "wide shot"
            notlar.append(f"shot {sh.get('shot')}: kurulum planı yok ({eski}); {sh['size']} yapıldı")
        if sh.get("angle") != "eye level":
            sh["angle"] = "eye level"
        if sh.get("movement") in KURULUM_HAREKET:
            sh["movement"] = KURULUM_HAREKET[sh["movement"]]
        # Kurulum planında sahnede o an bulunan herkes görünür
        bas = max(sh.get("kaynak_satirlar") or [1])
        orada = [k for k, n in ilk.items() if n <= bas]
        sh["characters"] = list(dict.fromkeys(list(sh.get("characters", [])) + orada))

    for i, sh in enumerate(shots):
        kaynak = sh.get("kaynak_satirlar") or []
        son = max(kaynak) if kaynak else 0
        # b) Sahneye henüz girmemiş karakter kadrajda olamaz
        erken = [k for k in sh.get("characters", []) if ilk.get(k, 0) > son]
        if erken:
            sh["characters"] = [k for k in sh["characters"] if k not in erken]
            notlar.append(f"shot {sh.get('shot')}: sahneye henüz girmemiş {', '.join(erken)} kadrajdan çıkarıldı")
            d = sh.get("dialogue") or {}
            if sh.get("lip_sync") and d.get("speaker") in erken:
                sh["lip_sync"] = False
        # c) Giriş planı: sahnenin ortasında giren karakter, girişi okunacak genişlikte gösterilir
        girenler = [k for k in sh.get("characters", []) if ilk.get(k, 0) in kaynak and ilk.get(k, 0) > 1
                    and satirlar.get(ilk[k], {}).get("tip") == "aksiyon"]
        if i > 0 and girenler and sh.get("size") in YAKIN and not sh.get("lip_sync"):
            notlar.append(f"shot {sh.get('shot')}: {', '.join(girenler)} sahneye giriyor; {sh['size']} → medium wide shot")
            sh["size"] = "medium wide shot"
        # d) Açı disiplini: sert açı yalnız insert / bakış açısı / çok yakın planda
        if i > 0 and sh.get("size") not in ACI_SERBEST and sh.get("angle") in ACI_YUMUSAT:
            sh["angle"] = ACI_YUMUSAT[sh["angle"]]
    return notlar


# ---------------------------------------------------------------- 2) doğrulama

def dogrula(cevap: dict, sahne: dict) -> list[str]:
    """dogrula_shot'a eklenen süreklilik kontrolleri (hata listesi)."""
    hatalar: list[str] = []
    shots = cevap.get("shots") or []
    satirlar = satir_haritasi(sahne)
    ilk = ilk_gorunus(sahne)
    # Planlar senaryo satırlarını iç içe geçiremez: sonraki plan, öncekinin kapsadığı son satırdan önce başlıyorsa
    # yalnız aynı anın başka açısı (satırları öncekinin alt kümesi) olabilir.
    for a, b in zip(shots, shots[1:]):
        ka, kb = a.get("kaynak_satirlar") or [], b.get("kaynak_satirlar") or []
        if ka and kb and min(kb) < max(ka) and not set(kb) <= set(ka):
            hatalar.append(f"shot {b.get('shot')}: kaynak satırlar {sorted(kb)}, önceki plan {sorted(ka)} satırına kadar "
                           "gitmişti; olaylar senaryo sırasıyla görünmeli (planları iç içe geçirme)")
    for sh in shots:
        kaynak = sh.get("kaynak_satirlar") or []
        son = max(kaynak) if kaynak else 0
        for k in sh.get("characters", []):
            if ilk.get(k, 0) > son:
                hatalar.append(f"shot {sh.get('shot')}: '{k}' sahneye {ilk[k]}. satırda giriyor, bu plan {son}. satırda; "
                               "henüz gelmemiş karakter kadrajda olamaz")
        m = ZAMAN_ATLAMA.search(sh.get("action", ""))
        if m and not any(SENARYO_ZAMAN.search(satirlar.get(n, {}).get("metin", "") or "") for n in kaynak):
            hatalar.append(f"shot {sh.get('shot')}: action'da senaryoda olmayan zaman atlaması ('{m.group(0)}'); "
                           "plan, kaynak satırdaki anı aynı zamanda gösterir")
    return hatalar


# ---------------------------------------------------------------- 3) eksen (180 derece) ve bakış

def eksen_ata(shots: list[dict], sahne: dict | None = None) -> dict[str, str]:
    """Sahnenin ana ikilisi (aynı planda en çok birlikte görünen iki karakter) için sabit ekran tarafı: sahneye önce
    giren solda, sonra giren sağda. Eksen sahne boyunca değişmez (180 derece kuralı). İkili yoksa boş sözlük."""
    birlikte: Counter = Counter()
    for sh in shots:
        kisiler = sorted(set(sh.get("characters", [])))
        for i in range(len(kisiler)):
            for j in range(i + 1, len(kisiler)):
                birlikte[(kisiler[i], kisiler[j])] += 1
    if not birlikte:
        return {}
    (a, b), _ = birlikte.most_common(1)[0]
    sira = ilk_gorunus(sahne) if sahne else {}
    if sira:
        a, b = sorted((a, b), key=lambda k: (sira.get(k, 10 ** 6), k))
    else:  # sahne yoksa plan sırasında ilk görünen solda
        gorunus = {}
        for n, sh in enumerate(shots):
            for k in sh.get("characters", []):
                gorunus.setdefault(k, n)
        a, b = sorted((a, b), key=lambda k: (gorunus.get(k, 10 ** 6), k))
    return {a: "left", b: "right"}


def yon_bilgisi(sh: dict, eksen: dict[str, str], sahnedekiler: set[str] | None = None) -> dict:
    """Planın ekran yönü: iki taraf da kadrajdaysa kim hangi tarafta; tek taraf kadrajdaysa bakışı karşı tarafa
    (eyeline match). sahnedekiler: o an sahnede bulunanlar (bakılacak kişi orada değilse bakış yazılmaz)."""
    if not eksen or sh.get("size") in {"insert"}:
        return {}
    kadraj = [k for k in sh.get("characters", []) if k in eksen]
    if len(kadraj) == 2:
        return {"taraf": {k: eksen[k] for k in kadraj}}
    if len(kadraj) == 1:
        k = kadraj[0]
        karsi = next(x for x in eksen if x != k)
        if sahnedekiler is None or karsi in sahnedekiler:
            return {"taraf": {k: eksen[k]}, "bakis": {k: KARSI[eksen[k]]}, "karsi": karsi}
    return {}


def yon_cumlesi(bilgi: dict, adlar: dict[str, str]) -> str:
    """yon_bilgisi -> video modeli için İngilizce cümle."""
    if not bilgi:
        return ""
    taraf = bilgi.get("taraf", {})
    if len(taraf) == 2:
        (a, ya), (b, yb) = sorted(taraf.items(), key=lambda x: x[1])
        return (f"{adlar.get(a, a)} stays on the {ya} side of the frame facing {KARSI[ya]}, "
                f"{adlar.get(b, b)} on the {yb} side facing {KARSI[yb]}")
    if len(taraf) == 1:
        (a, ya), = taraf.items()
        bakis = bilgi.get("bakis", {}).get(a)
        karsi = bilgi.get("karsi")
        if bakis and karsi:
            return f"{adlar.get(a, a)} is framed {ya} of center, looking toward frame {bakis} at {adlar.get(karsi, karsi)}"
    return ""


def ekran_yonu_ekle(shots: list[dict], sahne: dict | None = None) -> dict[str, str]:
    """Planlara 'ekran_yonu' alanı ekler (yerinde): {"taraf": {...}, "bakis": {...}, "karsi": ...}. Dönen: eksen."""
    eksen = eksen_ata(shots, sahne)
    ilk = ilk_gorunus(sahne) if sahne else {}
    for sh in shots:
        son = max(sh.get("kaynak_satirlar") or [0])
        sahnedekiler = {k for k, n in ilk.items() if n <= son} if ilk else None
        bilgi = yon_bilgisi(sh, eksen, sahnedekiler)
        if bilgi:
            sh["ekran_yonu"] = bilgi
        else:
            sh.pop("ekran_yonu", None)
    return eksen


def adlar_bible(bible: dict | None) -> dict[str, str]:
    """Karakter kimliği -> İngilizce prompt'ta kullanılacak ad (Türkçe harfli adlar 'the child' olur, multishot gibi)."""
    out = {}
    for c in (bible or {}).get("characters", []):
        ad = c.get("name") or c["id"]
        out[c["id"]] = ad if ad.isascii() else "the child"
    return out
