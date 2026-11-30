import json
from pathlib import Path

import pytest

KLASOR = Path(__file__).resolve().parent.parent / "senaryo_llm"


@pytest.fixture
def oku():
    """senaryo_llm/ altındaki örnek JSON'u okur."""
    return lambda ad: json.loads((KLASOR / ad).read_text(encoding="utf-8"))
