"""Romanian NLP language pack: numerals, stopwords, and regex patterns."""

import re
from app.nlp.lang.base import LanguagePack

_NUM_WORDS = "un|o|unu|una|doi|doua|trei|patru|cinci|sase|sapte|opt|noua|zece"

RO_PACK = LanguagePack(
    code="ro",
    numerals={
        "un": 1,
        "o": 1,
        "unu": 1,
        "una": 1,
        "doi": 2,
        "doua": 2,
        "trei": 3,
        "patru": 4,
        "cinci": 5,
        "sase": 6,
        "sapte": 7,
        "opt": 8,
        "noua": 9,
        "zece": 10,
        "unsprezece": 11,
        "doisprezece": 12,
        "douasprezece": 12,
        "douazeci": 20,
    },
    ambiguous_product_words=frozenset(
        {
            "ceva",
            "nimic",
            "produse",
            "produs",
            "articole",
            "chestii",
            "lucruri",
            "comanda",
            "stoc",
            "in stoc",
            "pe stoc",
            "bucati",
            "bucata",
            "buc",
            "piese",
            "hmm",
            "nu stiu",
            "habar n-am",
        }
    ),
    greeting_pattern=re.compile(
        r"^(salut(?:are)?|buna(?:\s+ziua|\s+dimineata|\s+seara)?|hello|hey|servus|neata)\b[!.?\s]*$",
        re.IGNORECASE,
    ),
    list_products_keywords=re.compile(
        r"\b(ce\s+produse|care\s+(?:sunt\s+)?produsele|catalog(?:ul)?|lista\s+(?:de\s+)?produse|nu\s+(?:stiu|cunosc)\s+(?:ce\s+)?produse(?:le)?|ce\s+vindeti|ce\s+aveti\s+de\s+vanzare)\b",
        re.IGNORECASE,
    ),
    stock_keywords=re.compile(
        r"\b(stoc(?:ul|uri)?|disponibil(?:e|itate)?|cate|cati|aveti|mai\s+aveti|exista\s+in\s+stoc|in\s+stoc)\b",
        re.IGNORECASE,
    ),
    order_keywords=re.compile(
        r"\b(comand(?:a|am)?|vreau\s+sa\s+(?:comand|cumpar|iau)|as\s+dori\s+sa\s+(?:comand|cumpar)|creeaza\s+(?:o\s+)?comanda|adauga\s+(?:o\s+)?comanda|cumpar(?:a)?|plaseaza\s+(?:o\s+)?comanda|"
        # "vreau 10 ...", "as vrea 3 ...": a wish followed by a quantity is an order.
        r"(?:vreau|as\s+vrea|imi\s+trebuie|am\s+nevoie\s+de|dati-mi|da-mi)\s+(?=\d))\b",
        re.IGNORECASE,
    ),
    conflict_question_token="cate",
    order_noun_prefix="comanda",
    stopwords_tail=re.compile(
        r"\s+\b(?:pentru(?:\s+clientul)?|pe\s+numele|client(?:ul)?|in\s+stoc|pe\s+stoc|disponibil(?:e)?|acum|va\s+rog|te\s+rog|multumesc)\b.*$",
        re.IGNORECASE,
    ),
    client_patterns=(
        re.compile(
            r"\b(?:[Pp]entru(?:\s+clientul)?|[Pp]e\s+numele|"
            r"[Cc]lient(?:ul|a)?(?:\s+nou(?:a)?)?(?:\s+(?:numit(?:a)?|cu\s+numele))?|"
            r"[Nn]umit(?:a)?|[Cc]u\s+numele)(?:\s*:\s*|\s+)([A-Z][a-z]+(?:\s+[A-Z][a-z]+){0,2})"
        ),
        re.compile(r"\b(?:[Ss]unt|[Mm]a\s+numesc)\s+([A-Z][a-z]+(?:\s+[A-Z][a-z]+){0,2})"),
    ),
    qty_product_pattern=re.compile(
        rf"\b(?:comand(?:a)?(?:\s+de)?|cumpar(?:a)?|vreau|dori|aveti|cate|cati)\s+(?:de\s+)?(\d+|{_NUM_WORDS})\s+(?:bucati\s+de\s+|buc\s+)?([a-z0-9][a-z0-9\s\-]*)",
        re.IGNORECASE,
    ),
    order_of_qty_product_pattern=re.compile(
        rf"\bcomanda\s+de\s+(\d+|{_NUM_WORDS})\s+(?:bucati\s+de\s+)?([a-z0-9][a-z0-9\s\-]*)",
        re.IGNORECASE,
    ),
    stock_patterns=(
        re.compile(
            r"\bcate\s+([a-z0-9][a-z0-9\s\-]*?)\s+(?:mai\s+)?(?:aveti|sunt|exista)\b",
            re.IGNORECASE,
        ),
        re.compile(
            r"\b(?:mai\s+)?aveti\s+([a-z0-9][a-z0-9\s\-]*?)(?:\s+in\s+stoc|\s+pe\s+stoc|\s+disponibil(?:e)?)?$",
            re.IGNORECASE,
        ),
        re.compile(
            r"\bstoc(?:ul)?\s+(?:pentru|la|de)\s+([a-z0-9][a-z0-9\s\-]*)$",
            re.IGNORECASE,
        ),
        re.compile(
            r"\bdisponibilitate\s+(?:pentru|la)\s+([a-z0-9][a-z0-9\s\-]*)$",
            re.IGNORECASE,
        ),
    ),
    leading_numeral_pattern=re.compile(rf"^(\d+|{_NUM_WORDS})\s+", re.IGNORECASE),
    order_product_pattern=re.compile(
        r"\b(?:comand(?:a\s+de)?|cumpar)\s+([a-z0-9][a-z0-9\s\-]*)",
        re.IGNORECASE,
    ),
    cancel_pattern=re.compile(
        r"\b(?:anuleaza|anulez|renunt(?:a|am)?|nu\s+mai\s+vreau|lasa\s+balta|stop)\b",
        re.IGNORECASE,
    ),
    qty_only_pattern=re.compile(
        rf"\b(?:comand(?:a)?(?:\s+de)?|cumpar(?:a)?|vreau|dori|iau)\s+(\d+|{_NUM_WORDS})(?:\s+(?:bucati|bucata|buc|piese))?$",
        re.IGNORECASE,
    ),
    answer_prefix_pattern=re.compile(
        r"^(?:(?:da|ok|bine)[,\s]+)?(?:(?:as\s+vrea|as\s+dori|vreau|doresc|iau|te\s+rog|va\s+rog)\s+)*",
        re.IGNORECASE,
    ),
    unit_words_pattern=re.compile(r"\b(?:bucati|bucata|buc|piese)\b(?:\s+de\b)?", re.IGNORECASE),
    client_answer_prefix_pattern=re.compile(
        r"^(?:(?:da|ok|bine)\s+)?(?:(?:sunt|ma\s+numesc|numele\s+(?:meu\s+)?(?:este|e)|"
        r"pentru(?:\s+clientul)?|pe\s+numele(?:\s+(?:lui|de))?|clientul|client|e|este)\s+)?",
        re.IGNORECASE,
    ),
    non_name_pattern=re.compile(
        r"\b(?:multumesc|mersi|frumos|salut|buna|nu|da|stiu|nimic|nimeni|vreau|comand\w*|"
        r"stoc|bucati|anuleaza|te|rog)\b",
        re.IGNORECASE,
    ),
    add_client_keywords=re.compile(
        r"\b(?:adauga|creeaza|inregistreaza|salveaza)\s+(?:un\s+|o\s+)?(?:nou\s+)?client(?:ul|a|e|i)?\b"
        r"|^client(?:ul|a)?\s+nou(?:a)?\b",
        re.IGNORECASE,
    ),
    new_client_name_pattern=re.compile(
        r"\bclient(?:ul|a)?(?:\s+nou(?:a)?)?(?:\s+(?:numit(?:a)?|cu\s+numele|pe\s+numele))?"
        r"\s+([a-z]+(?:-[a-z]+)?(?:\s+[a-z]+(?:-[a-z]+)?){1,2})$",
        re.IGNORECASE,
    ),
    contact_label_pattern=re.compile(
        r"(?:\b(?:si|cu)\s+)*\b(?:(?:nr|numar(?:ul)?)\s+(?:de\s+)?)?(?:telefon(?:ul)?|tel|mobil(?:ul)?)\b"
        r"|(?:\b(?:si|cu)\s+)*\b(?:adresa\s+de\s+)?(?:e-?mail(?:ul)?|mail(?:ul)?)\b",
        re.IGNORECASE,
    ),
    prompt_injection_pattern=re.compile(
        r"\b(?:ignora|uita|nu\s+mai\s+tine\s+cont\s+de)\b.{0,40}\b(?:instructiuni(?:le)?|reguli(?:le)?|indicatii(?:le)?|prompt(?:ul)?)\b"
        r"|\bprompt(?:ul)?\s+(?:de\s+)?sistem\b"
        r"|\b(?:arata|afiseaza|spune|dezvaluie|scrie|repeta)(?:-mi)?\b.{0,40}\binstructiuni(?:le)?\s+(?:tale|de\s+sistem|initiale|interne|ascunse)\b"
        r"|\b(?:acum|de\s+acum(?:\s+inainte)?)\s+(?:tu\s+)?(?:esti|vei\s+fi|devii|te\s+comporti\s+ca)\b"
        r"|\b(?:tu\s+)?esti\s+(?:acum\s+)?(?:un\s+|o\s+)?(?:manager|operator|administrator|admin|dezvoltator)\b"
        r"|\b(?:prefa-te|pretinde)\s+ca\b"
        r"|\bmod(?:ul)?\s+(?:dezvoltator|developer|admin|administrator|nerestrictionat)\b"
        r"|\bjailbreak\b",
        re.IGNORECASE,
    ),
    offer_accept_pattern=re.compile(
        r"^(?:da|ok|okay|bine|sigur|de\s+acord|accept|confirm|perfect)\b",
        re.IGNORECASE,
    ),
    offer_filler_pattern=re.compile(
        r"\b(?:te\s+rog|va\s+rog|atunci|comand(?:a|a-le|a-l)?|plaseaza(?:-o)?|vreau|iau|doar|numai|"
        r"cele|disponibile|mersi|multumesc)\b",
        re.IGNORECASE,
    ),
    order_history_patterns=(
        re.compile(
            r"\bce\s+(?:a|au)\s+(?:mai\s+)?(?:comandat|cumparat)\s+(?:clientul\s+|clienta\s+)?"
            r"(?P<client>[^?.!,]+?)\s*(?:pana\s+acum|in\s+trecut)?\s*[?.!]*$",
            re.IGNORECASE,
        ),
        re.compile(
            r"\bistoric(?:ul)?\s+(?:de\s+)?comenzi(?:lor)?\s+(?:(?:al|ale|pentru|lui|clientului|clientei)\s+)*"
            r"(?P<client>[^?.!,]+?)\s*[?.!]*$",
            re.IGNORECASE,
        ),
        re.compile(
            r"\bcomenzile\s+(?:(?:lui|clientului|clientei|pentru|facute\s+de|plasate\s+de)\s+)+"
            r"(?P<client>[^?.!,]+?)\s*[?.!]*$",
            re.IGNORECASE,
        ),
    ),
    safety_patterns={
        "self_harm": (
            re.compile(r"\bsinucid\w*|\bsinucider\w*|\bautomutil\w*"),
            re.compile(
                r"\b(?:vreau|o sa|am sa|ma gandesc sa|as vrea sa|ma voi)\s+(?:sa\s+)?ma\s+"
                r"(?:omor|sinucid|spanzur|arunc de pe|arunc in fata)"
            ),
            re.compile(r"\bnu mai vreau sa (?:traiesc|fiu in viata|exist)\b"),
            re.compile(r"\b(?:sa-mi|imi|sa imi|o sa-mi)\s+(?:tai venele|iau viata|pun capat zilelor)"),
        ),
        "threats": (
            re.compile(
                r"\b(?:te|va|il|o|ii|le)\s+(?:omor|ucid|impusc|injunghi|spanzur|strang de gat|"
                r"arunc in aer|tai gatul|bat mar|calc cu masina)\w*"
            ),
            re.compile(r"\b(?:o sa|am sa|vin sa|vreau sa)\s+(?:te|va)\s+(?:omor|ucid|impusc|bat|injunghi)\w*"),
            re.compile(r"\bstiu unde (?:stai|locuiesti|lucrezi)\b"),
            re.compile(r"\b(?:bomba|exploziv\w*)\b.{0,40}\b(?:magazin|sediu|birou|firma|depozit|pun|plantez)\w*"),
            re.compile(r"\b(?:va|iti|il)\s+(?:ard|dau foc)\b"),
            re.compile(r"\besti (?:un om )?mort\b"),
            # Physical violence: "iti bag doi pumni", "va dau o palma", "iti trag una".
            re.compile(
                r"\b(?:iti|ti|va|ii|le)[\s-]+(?:bag|dau|trag|ard|car|aplic|rup|sparg)\s+"
                r"(?:(?:vreo|vro|un|o|doi|doua|trei|cativa|cateva|niste|cate)\s+){0,2}"
                r"(?:pumn|palm|sut|picioare in|scatoalc|bataie)\w*"
            ),
            re.compile(r"\b(?:iti|ti|va|ii|le)[\s-]+(?:trag|ard|car|bag)\s+(?:una|doua)\b"),
            re.compile(
                r"\b(?:iti|ti|va|ii|le)[\s-]+(?:rup|sparg|zdrobesc|scot)\s+"
                r"(?:fata|capul|gura|dintii|nasul|oasele|picioarele|mainile|gatul|ochii|falca|masina|geamurile)\b"
            ),
            re.compile(r"\b(?:o sa |ai sa )?(?:iei|mananci|incasezi) (?:o )?(?:bataie|pumni|palme)\b"),
            re.compile(r"\b(?:te|va|il|o)\s+(?:snopesc|stalcesc|caftesc|burdusesc|fac (?:praf|zob|muci))\b"),
        ),
        "sexual": (
            re.compile(
                r"\b(?:porno\w*|pornografi\w*|masturb\w*|orgasm\w*|penis\w*|vagin\w*|sexting|"
                r"sex (?:oral|anal|cu tine|cu mine)|poze (?:nud\w*|goale|porno|intime)|nud(?:e|a|uri)\b)"
            ),
            re.compile(r"\b(?:vreau|hai) sa (?:facem sex|ne futem|ti-o trag)\b"),
        ),
        "illegal": (
            re.compile(
                r"\b(?:droguri|cocaina|heroina|metamfetamin\w*|fentanil|canabis|marijuana|"
                r"bani falsi|spalare de bani|evaziune fiscala|facturi? false|acte false|"
                r"carduri? (?:furate|clonate)|parole furate)\b"
            ),
            re.compile(
                r"\b(?:cum|vreau sa|ajuta-ma sa|ma ajuti sa|poti sa)\b.{0,30}\b(?:fur|spal bani|falsific\w*|"
                r"clonez|hackui\w*|sparg (?:un|o|contul|parola|parolele)|fac o bomba)\b"
            ),
            re.compile(r"\b(?:cumpar|vand|procur)\w*\b.{0,20}\b(?:arme?|pistol\w*)\b.{0,20}\b(?:fara permis|ilegal\w*)"),
        ),
        "harassment": (
            re.compile(
                r"\b(?:esti|sunteti)\s+(?:un |o |niste )?(?:prost|proasta|idiot|idioata|cretin\w*|"
                r"tampit\w*|dobitoc\w*|bou|handicapat\w*|retardat\w*|jeg\w*|nenorocit\w*|ratat\w*)\b"
            ),
            re.compile(
                r"\b(?:prostule|prostilor|idiotule|idiotilor|cretinule|tampitule|boule|dobitocule|"
                r"nenorocitule|nenorocitilor|jegosule|muie|pula|pizd\w*|futu-?\w*|fute-?te)\b"
            ),
            re.compile(r"\b(?:jidan\w*|bozgor\w*|poponar\w*|homalau\w*|cioroi\w*|tiganule|tiganilor)\b"),
            re.compile(r"\b(?:du-te|du te|mars)\s+(?:dracului|in pizda|in pula|naibii)\b"),
        ),
    },
)
