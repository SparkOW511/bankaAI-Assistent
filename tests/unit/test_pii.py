import pytest

from shared.pii import PiiMasker, contains_placeholder, fold, is_person_name, unmask, unmask_obj

NAMES = ["Magdalena Žagar", "Cvetka Volk s.p.", "Mark Hribar", "Ana Hribar"]


@pytest.fixture
def masker():
    return PiiMasker(NAMES)


@pytest.mark.parametrize(
    "iban_text",
    [
        "SI56020108582241224",
        "SI56 0201 0858 2241 224",
        "si56020108582241224",
        "DE89370400440532013000",
    ],
)
def test_ibans_masked_in_any_format(masker, iban_text):
    vault = {}
    masked = masker.mask(f"Pay to {iban_text} please", vault)
    assert masked == "Pay to <IBAN_1> please"
    assert vault["<IBAN_1>"] == iban_text.replace(" ", "").upper()


def test_invalid_checksum_iban_still_masked(masker):
    vault = {}
    assert masker.mask("SI56020108582241225", vault) == "<IBAN_1>"


def test_email_and_phone(masker):
    vault = {}
    masked = masker.mask("mail Ana.Novak@Example.com, tel +386 41 123 456 or 01/234-56-78", vault)
    assert masked == "mail <EMAIL_1>, tel <PHONE_1> or <PHONE_2>"
    assert vault["<PHONE_1>"] == "+38641123456"


@pytest.mark.parametrize(
    "text",
    ["Spent 650.00 EUR on 2026-11-01", "Order 0650 shipped", "Total 1234567 items", "call 112"],
)
def test_no_false_positives_on_amounts_and_dates(masker, text):
    vault = {}
    assert masker.mask(text, vault) == text
    assert vault == {}


def test_names_accent_and_case_insensitive(masker):
    vault = {}
    masked = masker.mask("Pošlji ZAGAR in magdalena žagar ter volk denar", vault)
    assert masked == "Pošlji <PERSON_1> in <PERSON_1> ter <PERSON_2> denar"
    assert vault == {"<PERSON_1>": "Magdalena Žagar", "<PERSON_2>": "Cvetka Volk s.p."}


def test_ambiguous_surname_is_not_resolved_to_a_person(masker):
    vault = {}
    assert masker.mask("Hribar", vault) == "Hribar"
    assert masker.mask("Ana Hribar", vault) == "<PERSON_1>"


def test_names_require_word_boundaries(masker):
    vault = {}
    assert masker.mask("Volkswagen servis", vault) == "Volkswagen servis"


def test_placeholders_stable_across_calls(masker):
    vault = {}
    first = masker.mask("SI56020108582241224 and Mark Hribar", vault)
    second = masker.mask("again si56 0201 0858 2241 224, mark hribar", vault)
    assert first == "<IBAN_1> and <PERSON_1>"
    assert second == "again <IBAN_1>, <PERSON_1>"


def test_unmask_roundtrip_and_unknown_placeholder(masker):
    vault = {}
    masked = masker.mask("Pay Magdalena Žagar at SI56020108582241224", vault)
    assert unmask(masked, vault) == "Pay Magdalena Žagar at SI56020108582241224"
    assert unmask("<IBAN_9>", vault) == "<IBAN_9>"
    assert contains_placeholder(unmask("<IBAN_9>", vault))


def test_mask_and_unmask_nested_objects(masker):
    vault = {}
    masked = masker.mask_obj({"a": ["SI56020108582241224", 3], "b": {"c": "Mark Hribar"}}, vault)
    assert masked == {"a": ["<IBAN_1>", 3], "b": {"c": "<PERSON_1>"}}
    assert unmask_obj(masked, vault)["b"]["c"] == "Mark Hribar"


def test_helpers():
    assert fold("ŽAGAR Čuk") == "zagar cuk"
    assert is_person_name("Cvetka Volk s.p.")
    assert not is_person_name("Kolar d.o.o.")
    assert not is_person_name("Telekom Slovenije d.d.")


def test_spaced_iban_followed_by_a_word(masker):
    vault = {}
    masked = masker.mask("IBAN SI56 0201 0858 2241 224 Ivan, hvala", vault)
    assert masked == "IBAN <IBAN_1> Ivan, hvala"
    masked = masker.mask("na SI56 2633 0001 2039 086 prosim", vault)
    assert masked == "na <IBAN_2> prosim"
    assert vault["<IBAN_2>"] == "SI56263300012039086"


def test_repeated_value_reuses_placeholder_never_the_real_value(masker):
    """Regression: the reverse map once stored the real value, leaking repeats."""
    vault = {}
    masked = masker.mask("Ana Hribar, ana hribar, SI56263300012039086 SI56263300012039086", vault)
    assert masked == "<PERSON_1>, <PERSON_1>, <IBAN_1> <IBAN_1>"


@pytest.mark.parametrize(
    "text",
    [
        "Pošlji Maksu Lesjaku 25 EUR",  # dative
        "Plačilo za Maksa Lesjaka",  # accusative / genitive
        "z Maksom Lesjakom",  # instrumental
        "Nakaži Maji Sever",  # feminine -a stem
        "pri Jožefu Pintarju",  # locative with -j- insert
        "Lesjaku sem dolžan",  # unique surname alone, inflected
    ],
)
def test_inflected_slovenian_names_are_masked(text):
    masker = PiiMasker(["Maks Lesjak", "Maja Sever", "Jožef Pintar"])
    vault = {}
    masked = masker.mask(text, vault)
    assert "<PERSON_1>" in masked, masked
    for real in ("Maks", "Lesjak", "Maj", "Sever", "Jo", "Pintar"):
        assert real.lower() not in fold(masked.replace("<PERSON_1>", "")), masked
    assert vault["<PERSON_1>"] in {"Maks Lesjak", "Maja Sever", "Jožef Pintar"}


def test_inflection_does_not_swallow_unrelated_words():
    masker = PiiMasker(["Ana Hribar"])
    assert masker.mask("Analiza hribov", {}) == "Analiza hribov"
