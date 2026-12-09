"""llm.sor / sor_json: sahte OpenAI istemcisiyle, ağ yok."""
from types import SimpleNamespace

import openai
import pytest

import llm


class SahteIstemci:
    def __init__(self, cevaplar):
        self.cevaplar = list(cevaplar)
        self.istekler = []
        self.chat = SimpleNamespace(completions=SimpleNamespace(create=self._create))

    def _create(self, **istek):
        self.istekler.append(istek)
        c = self.cevaplar.pop(0)
        if isinstance(c, Exception):
            raise c
        return SimpleNamespace(choices=[SimpleNamespace(finish_reason="stop", message=SimpleNamespace(content=c))],
                               usage=SimpleNamespace(prompt_tokens=1, completion_tokens=1))


@pytest.fixture
def istemci(monkeypatch):
    def kur(*cevaplar):
        i = SahteIstemci(cevaplar)
        monkeypatch.setattr(llm, "_istemci", lambda s: i)
        return i
    return kur


def test_sor_json_json_modunu_acar(istemci):
    i = istemci('{"a": 1}')
    veri, bilgi = llm.sor_json("Yalnızca JSON döndür.", "soru", "deepseek")
    assert veri == {"a": 1} and bilgi["saglayici"] == "deepseek"
    assert i.istekler[0]["response_format"] == {"type": "json_object"}


def test_istemde_json_kelimesi_yoksa_eklenir(istemci):
    i = istemci('{"a": 1}')
    llm.sor_json("Sen bir yazarsın.", "soru", "deepseek")
    assert "json" in i.istekler[0]["messages"][0]["content"].lower()


def test_duz_sor_json_modu_acmaz(istemci):
    i = istemci("metin")
    assert llm.sor("s", "u", "deepseek")[0] == "metin"
    assert "response_format" not in i.istekler[0]


def test_json_modu_reddedilirse_onsuz_tekrar(istemci):
    hata = openai.BadRequestError.__new__(openai.BadRequestError)  # SDK sürümünden bağımsız: HTTP yanıtı gerekmez
    Exception.__init__(hata, "response_format is not supported")
    i = istemci(hata, 'Cevap: {"a": 2}')
    assert llm.sor_json("json", "u", "kimi")[0] == {"a": 2}
    assert "response_format" in i.istekler[0] and "response_format" not in i.istekler[1]
