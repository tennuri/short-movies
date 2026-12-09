"""Ortak LLM çağırıcı: modüllerin ürettiği system/user mesajlarını bir modele gönderir.

Sağlayıcı tablosu video_senaryo/video2senaryo.py'deki SAGLAYICILAR ile aynı düzende
(OpenAI uyumlu uç noktalar, openai paketiyle).

    from llm import sor, sor_json
    metin, bilgi = sor(system, user)                    # varsayılan: deepseek
    veri, bilgi = sor_json(system, user, saglayici="deepseek")

Anahtar ortam değişkeninden okunur (deepseek: DEEPSEEK_API_KEY, kimi: MOONSHOT_API_KEY); dosyaya yazılmaz.
"""
from __future__ import annotations

import base64
import json
import os
import re
import time
from pathlib import Path

SAGLAYICILAR = {
    # ad: (ortam değişkeni, base_url, model, görüntü alır mı, max_tokens)
    # deepseek-flash = DeepSeek-V4.1-Flash-1017 (api-docs.deepseek.com, 2026-11); görsel alır, düşünme modu varsayılan açık
    "deepseek": ("DEEPSEEK_API_KEY", "https://api.deepseek.com", "deepseek-flash", True, 100000),  # azami 384K; düşünme de bundan yer
    "kimi": ("MOONSHOT_API_KEY", "https://api.moonshot.ai/v1", "kimi-k3.1-pro", True, 32000),
}
AZAMI_MAX_TOKENS = {"deepseek": 384000, "kimi": 96000}  # sağlayıcının izin verdiği üst sınır
VARSAYILAN = "deepseek"  # 2026-11-28: Kimi (Moonshot) bakiyesi bitti, DeepSeek V4.1 Flash'e geçildi
BEKLEMELER = (5, 15, 30, 60, 120, 180, 300)  # 429 / bağlantı / 5xx sonrası bekleme (sn)
# Moonshot hesabının eşzamanlılık sınırı 1 (429 mesajı: "max organization concurrency: 1").
# Bir çağrı 2-5 dk sürdüğü için başka bir süreç aynı anda çağırırsa bekleme uzun olmalı.
AZAMI_ESZAMANLI = {"kimi": 1, "deepseek": 4}
# JSON modu (response_format json_object) destekleyen sağlayıcılar: cevap tek geçerli JSON nesnesi olur; kod bloğu,
# önsöz ya da ikinci nesne (2026-11-30 previz jürisi "Extra data") gelmez. Şema yine yerelde jsonschema ile doğrulanır.
JSON_MODU = {"deepseek", "kimi"}

import threading  # noqa: E402

_ESZAMANLI = {ad: threading.Semaphore(n) for ad, n in AZAMI_ESZAMANLI.items()}
# Proje başına içerik kuralı (proje.json "icerik_kurallari"): watcher açılışta ayarlar, her sistem istemine eklenir.
ICERIK_KURALI: str | None = None
# Proje dili (proje.json "dil"): "en" ise replik ve aksiyon metinleri İngilizce; istemlerdeki Türkçe talimatın önüne geçer.
DIL_KURALI: str | None = None
_istemciler: dict = {}


def _istemci(saglayici: str):
    if saglayici not in _istemciler:
        from openai import OpenAI

        anahtar, base_url = SAGLAYICILAR[saglayici][:2]
        if not os.environ.get(anahtar):
            raise RuntimeError(f"{anahtar} tanımlı değil")
        _istemciler[saglayici] = OpenAI(api_key=os.environ[anahtar], base_url=base_url, max_retries=4, timeout=600)
    return _istemciler[saglayici]


def _icerik(user: str, gorseller: list[Path] | None, gorsel_destegi: bool):
    if not gorseller:
        return user
    if not gorsel_destegi:
        raise RuntimeError("bu sağlayıcı görsel almıyor")
    parcalar = [{"type": "text", "text": user}]
    for g in gorseller:
        tur = "png" if g.suffix.lower() == ".png" else "jpeg"
        veri = base64.standard_b64encode(g.read_bytes()).decode("ascii")
        parcalar.append({"type": "image_url", "image_url": {"url": f"data:image/{tur};base64,{veri}"}})
    return parcalar


def sor(system: str, user: str, saglayici: str = VARSAYILAN, gorseller: list[Path] | None = None,
        max_tokens: int | None = None, json_modu: bool = False) -> tuple[str, dict]:
    import openai

    _, _, model, gorsel, max_tok = SAGLAYICILAR[saglayici]
    system_ham = system  # kesilince yeniden çağrıda kurallar iki kez eklenmesin
    if ICERIK_KURALI:
        system = f"{system}\n\n# İçerik kuralları (bu projede bağlayıcı, diğer her talimatın önünde)\n{ICERIK_KURALI}"
    if DIL_KURALI:
        system = f"{system}\n\n# Dil (bu projede bağlayıcı)\n{DIL_KURALI}"
    t = time.time()
    istek = dict(model=model, max_tokens=max_tokens or max_tok,
                 messages=[{"role": "system", "content": system},
                           {"role": "user", "content": _icerik(user, gorseller, gorsel)}])
    if json_modu and saglayici in JSON_MODU:
        istek["response_format"] = {"type": "json_object"}
        if "json" not in (system + user).lower():  # DeepSeek JSON modu istemde "json" kelimesini şart koşuyor
            istek["messages"][0]["content"] += "\n\nReturn a single JSON object."
    for deneme in range(len(BEKLEMELER) + 1):
        try:
            with _ESZAMANLI[saglayici]:
                yanit = _istemci(saglayici).chat.completions.create(**istek)
            break
        except openai.BadRequestError as e:
            # Model JSON modunu desteklemiyorsa bir kez onsuz dene; metinden ayıklama (json_ayikla) yine çalışır.
            if "response_format" not in istek or "response_format" not in str(e):
                raise
            print(f"   [llm] JSON modu reddedildi, onsuz tekrar: {e}")
            istek.pop("response_format")
            continue
        except (openai.RateLimitError, openai.APIConnectionError, openai.InternalServerError) as e:
            # Hesabın eşzamanlı istek sınırı düşük; SDK'nın kısa bekleyişleri yetmiyor.
            if deneme == len(BEKLEMELER):
                raise
            bekle = BEKLEMELER[deneme]
            print(f"   [llm] {type(e).__name__}, {bekle} sn sonra tekrar ({deneme + 1}/{len(BEKLEMELER)})")
            time.sleep(bekle)
    secim = yanit.choices[0]
    if secim.finish_reason == "length":
        kullanilan = istek["max_tokens"]
        if kullanilan < AZAMI_MAX_TOKENS.get(saglayici, kullanilan):  # düşünme token'ları da yer: bir kez büyüterek dene
            yeni = min(kullanilan * 3, AZAMI_MAX_TOKENS[saglayici])
            print(f"   [llm] yanıt {kullanilan} token'da kesildi, {yeni} ile tekrar")
            return sor(system_ham, user, saglayici, gorseller, yeni, json_modu)
        # kimi-k3.1-pro ve deepseek-flash akıl yürütme modelleri: düşünme token'ları da bu sınırdan yer.
        raise RuntimeError("yanıt max_tokens sınırında kesildi")
    u = yanit.usage
    bilgi = {
        "saglayici": saglayici, "model": model, "sure_sn": round(time.time() - t, 1),
        "girdi_token": getattr(u, "prompt_tokens", None), "cikti_token": getattr(u, "completion_tokens", None),
        "dusunme_token": getattr(getattr(u, "completion_tokens_details", None), "reasoning_tokens", None),
    }
    return (secim.message.content or "").strip(), bilgi


def json_ayikla(metin: str) -> dict:
    """Modeller bazen JSON'u kod bloğuna sarar ya da önüne bir cümle ekler; ilk {...} nesnesini çıkar."""
    m = re.search(r"```(?:json)?\s*(.*?)```", metin, re.S)
    if m:
        metin = m.group(1)
    bas, son = metin.find("{"), metin.rfind("}")
    if bas == -1 or son == -1:
        raise ValueError(f"cevapta JSON nesnesi yok: {metin[:200]!r}")
    try:
        return json.loads(metin[bas:son + 1])
    except json.JSONDecodeError as e:
        if "Extra data" not in str(e):
            raise
        # 2026-11-30 previz jürisi: ilk nesneden sonra ikinci bir {...} / açıklama geldi; ilk nesneyi al
        return json.JSONDecoder().raw_decode(metin[bas:])[0]


def sor_json(system: str, user: str, saglayici: str = VARSAYILAN, **kw) -> tuple[dict, dict]:
    kw.setdefault("json_modu", True)
    metin, bilgi = sor(system, user, saglayici, **kw)
    return json_ayikla(metin), bilgi
