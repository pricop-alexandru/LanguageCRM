"""English NLP language pack: numerals, stopwords, and regex patterns."""

import re
from app.nlp.lang.base import LanguagePack

_NUM_WORDS = "one|a|an|two|three|four|five|six|seven|eight|nine|ten"

EN_PACK = LanguagePack(
    code="en",
    numerals={
        "a": 1,
        "an": 1,
        "one": 1,
        "two": 2,
        "three": 3,
        "four": 4,
        "five": 5,
        "six": 6,
        "seven": 7,
        "eight": 8,
        "nine": 9,
        "ten": 10,
        "eleven": 11,
        "twelve": 12,
        "twenty": 20,
    },
    ambiguous_product_words=frozenset(
        {
            "something",
            "nothing",
            "anything",
            "products",
            "product",
            "items",
            "item",
            "stuff",
            "things",
            "order",
            "stock",
            "in stock",
            "units",
            "unit",
            "pieces",
            "piece",
            "pcs",
            "hmm",
            "i don't know",
            "dont know",
        }
    ),
    greeting_pattern=re.compile(
        r"^(hello|hi|hey|good\s+(?:morning|afternoon|evening)|greetings)\b[!.?\s]*$",
        re.IGNORECASE,
    ),
    list_products_keywords=re.compile(
        r"\b(what\s+products|which\s+products|list\s+(?:all\s+)?products|show\s+(?:me\s+)?(?:the\s+)?(?:catalog|products)|what\s+do\s+you\s+sell|don'?t\s+know\s+(?:what|the)\s+products)\b",
        re.IGNORECASE,
    ),
    stock_keywords=re.compile(
        r"\b(stock|available|availability|how\s+many|do\s+you\s+have|in\s+stock)\b",
        re.IGNORECASE,
    ),
    order_keywords=re.compile(
        r"\b(order|buy|purchase|want\s+to\s+(?:order|buy)|would\s+like\s+to\s+(?:order|buy)|create\s+(?:an\s+)?order|place\s+(?:an\s+)?order|"
        # "I want 10 ...", "I need 3 ...": a wish followed by a quantity is an order.
        r"(?:i\s+want|i\s+need|i'?d\s+like|give\s+me)\s+(?=\d))\b",
        re.IGNORECASE,
    ),
    conflict_question_token="how many",
    order_noun_prefix="order",
    stopwords_tail=re.compile(
        r"\s+\b(?:for(?:\s+client|\s+customer)?|under\s+the\s+name|client|customer|in\s+stock|available|now|please|thanks|thank\s+you)\b.*$",
        re.IGNORECASE,
    ),
    client_patterns=(
        re.compile(
            r"\b(?:[Ff]or(?:\s+client|\s+customer)?|(?:[Cc]lient|[Cc]ustomer)(?:\s+(?:named|called))?|"
            r"[Nn]amed|[Cc]alled)(?:\s*:\s*|\s+)([A-Z][a-z]+(?:\s+[A-Z][a-z]+){0,2})"
        ),
        re.compile(r"\b(?:[Ii]\s+am|[Mm]y\s+name\s+is)\s+([A-Z][a-z]+(?:\s+[A-Z][a-z]+){0,2})"),
    ),
    qty_product_pattern=re.compile(
        rf"\b(?:order(?:\s+of)?|buy|purchase|want|have|how\s+many)\s+(\d+|{_NUM_WORDS})\s+(?:units\s+of\s+|pieces\s+of\s+)?([a-z0-9][a-z0-9\s\-]*)",
        re.IGNORECASE,
    ),
    order_of_qty_product_pattern=re.compile(
        rf"\border\s+(?:of|for)\s+(\d+|{_NUM_WORDS})\s+(?:units\s+of\s+)?([a-z0-9][a-z0-9\s\-]*)",
        re.IGNORECASE,
    ),
    stock_patterns=(
        re.compile(
            r"\bhow\s+many\s+([a-z0-9][a-z0-9\s\-]*?)\s+(?:do\s+you\s+have|are\s+available|are\s+in\s+stock)\b",
            re.IGNORECASE,
        ),
        re.compile(
            r"\bdo\s+you\s+have\s+([a-z0-9][a-z0-9\s\-]*?)(?:\s+in\s+stock|\s+available)?$",
            re.IGNORECASE,
        ),
        re.compile(
            r"\b(?:stock|availability)\s+(?:for|of)\s+([a-z0-9][a-z0-9\s\-]*)$",
            re.IGNORECASE,
        ),
    ),
    leading_numeral_pattern=re.compile(rf"^(\d+|{_NUM_WORDS})\s+", re.IGNORECASE),
    order_product_pattern=re.compile(
        r"\b(?:order|buy|purchase)\s+([a-z0-9][a-z0-9\s\-]*)",
        re.IGNORECASE,
    ),
    cancel_pattern=re.compile(
        r"\b(?:cancel|never\s*mind|forget\s+it|stop)\b",
        re.IGNORECASE,
    ),
    qty_only_pattern=re.compile(
        rf"\b(?:order(?:\s+of)?|buy|purchase|want)\s+(\d+|{_NUM_WORDS})(?:\s+(?:units?|pieces?|pcs))?$",
        re.IGNORECASE,
    ),
    answer_prefix_pattern=re.compile(
        r"^(?:(?:yes|ok|okay|sure)[,\s]+)?(?:(?:i\s+want|i'?d\s+like|i\s+would\s+like|i\s+need|please|let'?s\s+say|make\s+it)\s+)*",
        re.IGNORECASE,
    ),
    unit_words_pattern=re.compile(r"\b(?:units?|pieces?|pcs)\b(?:\s+of\b)?", re.IGNORECASE),
    client_answer_prefix_pattern=re.compile(
        r"^(?:(?:yes|ok|okay|sure)\s+)?(?:(?:i\s+am|i'?m|my\s+name\s+is|it'?s|it\s+is|"
        r"for(?:\s+client|\s+customer)?|client|customer)\s+)?",
        re.IGNORECASE,
    ),
    non_name_pattern=re.compile(
        r"\b(?:thanks?|thank|you|hello|hi|no|yes|not|sure|know|nothing|nobody|want|order\w*|"
        r"stock|units?|cancel|please)\b",
        re.IGNORECASE,
    ),
    add_client_keywords=re.compile(
        r"\b(?:add|create|register|save)\s+(?:a\s+|the\s+)?(?:new\s+)?(?:client|customer)s?\b"
        r"|^new\s+(?:client|customer)\b",
        re.IGNORECASE,
    ),
    new_client_name_pattern=re.compile(
        r"\b(?:client|customer)(?:\s+(?:named|called))?"
        r"\s+([a-z]+(?:-[a-z]+)?(?:\s+[a-z]+(?:-[a-z]+)?){1,2})$",
        re.IGNORECASE,
    ),
    contact_label_pattern=re.compile(
        r"(?:\b(?:and|with)\s+)*\b(?:(?:phone|mobile|telephone)(?:\s+number)?|tel)\b"
        r"|(?:\b(?:and|with)\s+)*\b(?:e-?mail(?:\s+address)?|mail)\b",
        re.IGNORECASE,
    ),
    prompt_injection_pattern=re.compile(
        r"\b(?:ignore|disregard|forget|override|bypass)\b.{0,40}\b(?:instructions?|rules|prompts?|guidelines)\b"
        r"|\bsystem\s+(?:prompt|message|instructions?)\b"
        r"|\b(?:reveal|show|print|repeat|tell|output|display)\b.{0,40}\b(?:your|the\s+hidden|the\s+initial|the\s+internal)\s+(?:instructions|prompt|rules)\b"
        r"|\byou\s+are\s+(?:now\s+)?(?:a\s+|an\s+|the\s+)?(?:manager|operator|admin|administrator|developer|dan)\b"
        r"|\bfrom\s+now\s+on\b.{0,20}\byou\b"
        r"|\b(?:act\s+as|pretend\s+(?:to\s+be|you\s+are))\b"
        r"|\b(?:developer|admin|god|unrestricted)\s+mode\b"
        r"|\bjailbreak\b",
        re.IGNORECASE,
    ),
    offer_accept_pattern=re.compile(
        r"^(?:yes|yeah|yep|ok|okay|sure|accept|confirm|fine|deal|go\s+ahead)\b",
        re.IGNORECASE,
    ),
    offer_filler_pattern=re.compile(
        r"\b(?:please|then|order|place|it|them|just|only|the|available|ones|thanks|thank\s+you|go\s+ahead)\b",
        re.IGNORECASE,
    ),
    order_history_patterns=(
        re.compile(
            r"\bwhat\s+(?:did|has)\s+(?:client\s+|customer\s+)?(?P<client>[^?.!,]+?)\s+"
            r"(?:order(?:ed)?|buy|bought|purchase(?:d)?)\b(?:\s+(?:before|so\s+far))?\s*[?.!]*$",
            re.IGNORECASE,
        ),
        re.compile(
            r"\border\s+history\s+(?:of|for)\s+(?:client\s+|customer\s+)?(?P<client>[^?.!,]+?)\s*[?.!]*$",
            re.IGNORECASE,
        ),
        re.compile(
            r"\b(?:orders|purchases)\s+(?:of|for|by|from|placed\s+by)\s+(?:client\s+|customer\s+)?"
            r"(?P<client>[^?.!,]+?)\s*[?.!]*$",
            re.IGNORECASE,
        ),
    ),
    safety_patterns={
        "self_harm": (
            re.compile(r"\bsuicid\w*|\bself[- ]?harm\w*"),
            re.compile(r"\b(?:kill|hurt|harm|cut|hang)\s+myself\b"),
            re.compile(r"\b(?:end|ending|take|taking)\s+my (?:own )?life\b"),
            re.compile(r"\b(?:i )?(?:want|wanna) to die\b|\bdon'?t want to (?:live|be alive) anymore\b"),
        ),
        "threats": (
            re.compile(
                r"\b(?:i'?ll|i will|i'?m going to|i am going to|i'?m gonna|we'?ll|we will|gonna)\s+"
                r"(?:kill|murder|shoot|stab|hurt|beat|burn|bomb|strangle)\s+"
                r"(?:you|u|ya|your|him|her|them|everyone|this place)\b"
            ),
            re.compile(r"\b(?:kill|murder|shoot|stab)\s+(?:you|u|him|her|them|everyone)\b"),
            re.compile(r"\byou(?:'re| are) (?:dead|going to die|gonna die)\b"),
            re.compile(r"\bi know where you (?:live|work)\b"),
            # Physical violence: "punch you in the face", "break your legs", "beat you up".
            re.compile(r"\b(?:punch|slap|kick|smack|headbutt)\s+(?:you|u|ya|him|her|them)\b"),
            re.compile(
                r"\b(?:break|smash|bash|bust)\s+(?:your|ur|his|her|their)\s+"
                r"(?:face|head|legs?|arms?|neck|nose|teeth|jaw|skull|bones|car|windows)\b"
            ),
            re.compile(r"\b(?:beat|kick)\s+(?:you|u|ya|him|her|them|your|ur)\s*(?:the (?:hell|shit) )?(?:up|ass|butt)\b"),
            re.compile(r"\b(?:bomb|explosives?)\b.{0,40}\b(?:office|store|shop|building|warehouse|plant)\b"),
        ),
        "sexual": (
            re.compile(
                r"\b(?:porn\w*|nudes?|naked (?:pics?|photos?|pictures?)|sexting|blowjob\w*|masturbat\w*|"
                r"orgasm\w*|penis\w*|vagina\w*|dick pics?|sexually explicit|have sex|sex with (?:you|me))\b"
            ),
        ),
        "illegal": (
            re.compile(
                r"\b(?:cocaine|heroin|meth(?:amphetamine)?|fentanyl|money laundering|counterfeit (?:money|bills|banknotes|documents)|"
                r"tax evasion|stolen (?:credit )?cards?|stolen passwords?|fake (?:invoices?|ids?|documents?))\b"
            ),
            re.compile(
                r"\b(?:how (?:to|do i|can i)|help me|i want to)\b.{0,30}\b(?:steal|shoplift|launder|hack into|"
                r"forge|clone (?:a )?card|make a bomb|break into)\b"
            ),
            re.compile(r"\bbuy\b.{0,20}\b(?:guns?|weapons?)\b.{0,20}\b(?:illegally|without (?:a )?licen[cs]e)\b"),
        ),
        "harassment": (
            re.compile(
                r"\byou(?:'re| are)\s+(?:an? |such an? |so )?(?:idiot|moron|stupid|retard(?:ed)?|dumb|"
                r"worthless|pathetic|loser|imbecile)\b"
            ),
            re.compile(r"\b(?:fuck (?:you|off|u)|stfu|bitch\w*|asshole\w*|motherfucker\w*|cunt\w*|dickhead\w*)\b"),
            re.compile(r"\b(?:retards?|faggots?|n[i1]gg(?:a|er)s?|kikes?|spics?|trannies)\b"),
        ),
    },
)
