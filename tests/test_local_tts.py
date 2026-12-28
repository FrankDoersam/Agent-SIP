from decimal import Decimal
from app.local_tts import money, number

def test_money():
    assert money(Decimal("1.85")) == "ein Euro und fünfundachtzig Cent"
    assert money(Decimal("0.50")) == "fünfzig Cent"
    assert money(Decimal("2.00")) == "zwei Euro"
    assert number(2000) == "zweitausend"
