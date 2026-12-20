"""Ordinary English (and everyday Hinglish) words: used only by the entity scan to decide that a word in a question
is NOT a company name (ask-ai-chatbot.md rule 15c, D12).

Why: the symbol index holds about 2,400 names, and many are close to an everyday word ("chances" is one edit from COHANCE,
"reliable" and "amber" are tickers). A message such as "what are the chances of it going up in the next 30 days" names no stock.
The scan therefore never turns a plain word into a stock by typo or prefix, and takes a plain word that equals a ticker or name
only when it is written in capitals (ticker style, "AMBER"). The router model, which reads the whole sentence, still names
such a company when the user means one, and its mentions are resolved without this filter.

This is NOT intent detection and decides nothing about what the user wants. It holds common vocabulary, not stock names: a word
that is a popular company name people type in lowercase (reliance, titan, eternal, tata, bajaj, hero, page, power, bank ...)
must never be added here. Inflections are handled by `is_plain_word` (plural, past, -ing, -er, -est, -ly).
"""
from __future__ import annotations

_BASE = """
a able about above accept access account across act action active actually add address after again against age ago agree ahead
air all allow almost alone along already also always among amount and angry another answer any anyone anything appear area around
arrive ask asset assets attention available average avoid away back bad balance base basic basically be beat beautiful because
become before begin behind believe below benefit best better between big bit bounce boring both bottom bought bring broad
brought build business busy but buy by call calm can cap caps care careful carry case cash catch cause chance change cheap
check choice choose clear clearly close closed cold collect colour color come coming common company compare compared complete
concern condition confident consider constant contact continue control cool correct cost could count country course cover
crash create current customer cut daily danger dark data date day deal decide decision deep define delay depend detail develop
difference different difficult direct direction discuss do does doing done double doubt down draw drop due during each early
earn easy effect either else end enough enter entire especially even evening event ever every exact exactly example exchange
excited expect expensive experience explain extra eye fact fail fall false family far fast fear feel few field fight figure
fill final find fine finish firm first fit five fix flat focus follow food for force forget form forward four free fresh friend
from front full fund future gain game general get give given glad go goal going gone good got great green grew grow growing
growth guess guide had half hand happen happening happy hard has hate have he head hear heard help here hide high highest hold
home hope hot hour house how however huge hundred hurry i idea ideas if imagine important in include income increase indeed
information inside instead interest interesting into is issue it item its job join jump just keep kind knew know known large
last late later laugh lead learn least leave left less let level lie light like likely limit line list listen little live
local long look lose loss lost lot love low lower luck made main make man many map mark market mass match matter may maybe
me mean meaning meant measure meet member mention method middle might mind minute miss mistake mix modern moment money month
months more morning most move much must my name near need never new news next nice night no none normal not note nothing
notice now number numbers obvious odd odds of off offer often old on once one only open opinion opportunity option or order
other our out outside over own paper part particular partner past pay pain people per percent perfect perform
performance performing period person pick picture place plan play please plus point poor popular position positive possible
pretty price prior probability probable problem process profit promise protect prove provide public pull purpose push put
quality question quick quickly quiet quite rank rate rather reach read ready real really reason receive recent record red
reduce regular relax release rely remain remember remove repeat report require rest result results return rich ride right rise
risk risky road rock room round rule run safe safer safest sale same save say scare score scores season second see seem sell
send sense serious set several shape share sharp shift short should show side sign signal similar simple simply since single
sit situation size skip sleep slow slowly small smart smooth so social soft solid some someone something sometimes soon sorry
sort sound source space speak special speed spend split stable stage stand standard start stay steady step stick still
stop story straight strange strategy strong study stuff style subject success such sudden suggest suggestion summary sure
surprise sustain system take talk target task teach team tell ten term test than thank that the their them then theory there
these they thing think third this those though thought three through tight time tip tips to today together told tomorrow
tonight too took top total touch toward trade traded trader trading trap tree trend trending trends true trust truth try turn
two type under understand unless until up update updated upon us use used useful usual usually value variety very view wait
walk want warm warning was watch way we weak week weeks well went were what when where whether which while white who whole
why wide will win wise wish with within without wonder word words work world worry worse worst worth would write wrong year
years yes yesterday yet you young your
mutual funds etf index beta alpha bond bonds large mid micro penny blue chip chips equity equities ratio ratios yield yields
mid midcap smallcap largecap gem gems hidden preferably preferred general sharpe volatility sector sectors portfolio holding holdings dividend dividends momentum reliable amber
gold silver crude bull bear bullish bearish rally correction volatile volatility liquid liquidity quarter quarterly
annual yearly earnings revenue sales margin debt overvalued undervalued breakout support resistance
candle candles volume entry exit stoploss beginner beginners expert experts advice advise advisor suggestions picks
shortlist retirement retire pension savings invest investing investor investors investment investments
apex global globe slowdown economy economic economics inflation recession leader leaders laggard laggards gainer gainers loser losers mover movers
oil gas energy commodity commodities geopolitical politics election elections government policy budget rates repo war crisis growth
trillion billion million crore lakh bluechip bluechips diversified diversify diversification stoploss trace traces
outlook forecast predict prediction predictions compliant compliance halal ethical islamic criteria filter screen
kya hai hain ho hoga hogi honge kab kaun kaise kitna kitne kyun kyu nahi nahin mein me se ko ki ka ke liye lie par pe aur ya
bhi abhi aaj kal agle pichle mahine mahina saal din hafte hafta kuch koi acha accha achha batao bataiye dikhao dikhaiye chahiye
lena lene dena mera meri mere mujhe aap tum main hum yeh ye woh wo sa si jayega jayegi jaega upar neeche badhega girega
bazaar paisa paise rupee rupees rupaye lagao lagana bechna kharidna kaisa kaisi
""".split()

PLAIN = frozenset(_BASE)


def _stems(word: str):
    yield word
    for suf in ("ies", "es", "s", "ed", "ing", "er", "est", "ly", "d", "r"):
        if len(word) > len(suf) + 2 and word.endswith(suf):
            stem = word[: -len(suf)]
            yield stem
            yield stem + "e"
            yield stem + "y"
            if len(stem) > 3 and stem[-1] == stem[-2]:      # running -> run
                yield stem[:-1]


def is_plain_word(token: str) -> bool:
    """True for an ordinary English or everyday Hinglish word (or an inflection of one); False for anything that may be a name."""
    w = token.strip().lower().replace("'", "")
    if not w or not w.isalpha():
        return False
    return any(s in PLAIN for s in _stems(w))
