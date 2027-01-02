"""Search and paging for the car, customer and sales lists.

A search splits the typed text into words. A record matches when every word matches at least one
of its listed fields, ignoring case, so words may come from different fields. Words are
never joined, so "Team 2 0919 222 3333" can match a name and a phone. Phone digits are compared in
the stored 09XXXXXXXXX form, and a typed country code is read as the 0 it replaces.

Callers pass only the records the login may see, so a search never finds another agent's record.
"""

import re
import unicodedata
from urllib.parse import urlencode

from django.core.paginator import Paginator
from django.db.models import Q

from .models import normalize_phone

PAGE_SIZE = 20
# A word that can be part of a phone number: digits and the usual punctuation.
PHONE_WORD = re.compile(r"[\d+().-]+")
# What may stand between a country code and the number, including the 0 in "+63 (0) 917".
AFTER_CODE = r"[\s().-]*(?:0[\s().-]*)?(?=[1-9])"
PLUS_63 = re.compile(r"(?<!\S)\(?\+\s*63" + AFTER_CODE)
# Without the plus, 63 or 0063 can be a country code only before a whole number of 9 digits or more,
# so a fragment such as 634 or 0063 is never rewritten.
PLAIN_63 = re.compile(r"(?<!\S)\(?(?:00)?63" + AFTER_CODE + r"(?=\d(?:[\s().-]*\d){8})")
LOOSE_PUNCTUATION = re.compile(r"(?<!\S)[+().-]+(?!\S)")
# Longer than any year, so a huge page number goes to the last page, not to an error.
HUGE_PAGE = 10**9


def clean_query(text):
    """The search as typed, with NUL bytes removed. PostgreSQL refuses NUL bytes in text."""
    return (text or "").replace("\x00", "").strip()


def readings(query):
    """The ways to read a query, each a list of words. A customer is found when one of them matches.

    As typed; with each +63 as a 0; and with 63 or 0063 before a whole number as a 0 too. The last
    is only a possible reading, because those digits can also be part of a name or an email.
    """
    plus = PLUS_63.sub("0", unicodedata.normalize("NFKC", query))
    plus = LOOSE_PUNCTUATION.sub(" ", plus)
    found = []
    for text in (query, plus, PLAIN_63.sub("0", plus)):
        words = text.split()
        if words and words not in found:
            found.append(words)
    return found


def _phone_digits(word):
    """The digits to look for in a phone, or "". A +63 with no number after it is not a search."""
    if not PHONE_WORD.fullmatch(word) or word.lstrip("(").startswith("+63"):
        return ""
    return re.sub(r"\D", "", word)


def _any_of(word, lookups):
    """True when `word` matches at least one of the lookups, each a case-insensitive contains."""
    match = Q()
    for lookup in lookups:
        match |= Q(**{f"{lookup}__icontains": word})
    return match


def _year_of(word, lookup):
    """A word of up to five digits can be a year. Anything else cannot match a year."""
    if word.isdecimal() and len(word) <= 5:
        return Q(**{lookup: int(word)})
    return Q(pk__in=[])


def search_cars(cars, query):
    match = Q()
    for word in query.split():
        clause = _any_of(word, ["make", "model", "vin", "color"]) | _year_of(word, "year")
        match &= clause
    return cars.filter(match)


def search_customers(customers, query):
    # Each stored phone in the one form, read once for the whole search.
    stored = {
        pk: normalize_phone(phone)
        for pk, phone in customers.exclude(phone="").values_list("pk", "phone")
    }

    def every_word(words):
        match = Q()
        for word in words:
            clause = _any_of(word, ["name", "email", "phone", "agent__name"])
            digits = _phone_digits(word)
            if digits:
                clause |= Q(pk__in=[pk for pk, phone in stored.items() if digits in phone])
            match &= clause
        return match

    match = Q()
    for words in readings(query):
        match |= every_word(words)
    return customers.filter(match)


def search_sales(sales, query):
    match = Q()
    for word in query.split():
        clause = _any_of(
            word, ["car__make", "car__model", "car__vin", "customer__name", "agent__name"]
        ) | _year_of(word, "car__year")
        match &= clause
    return sales.filter(match)


def paginate(records, page_text, filters):
    """The page asked for, with what its links need.

    `page_text` is the page number as typed. Zero, negative and words show the first page. A
    number past the end shows the last page. `filters` are the search values to keep in the links;
    empty ones are left out.
    """
    paginator = Paginator(records, PAGE_SIZE)
    page = paginator.get_page(_page_number(page_text))
    kept = [(name, value) for name, value in filters.items() if value]
    return {
        "page": page,
        "page_range": list(paginator.get_elided_page_range(page.number, on_each_side=1, on_ends=1)),
        "page_query": urlencode(kept),
    }


def _page_number(text):
    text = (text or "").strip()
    if not text.isdecimal():
        return 1
    if len(text) > 9:
        return HUGE_PAGE
    return max(int(text), 1)
