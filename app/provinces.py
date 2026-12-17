"""Static table of Thailand's 77 provinces (Thai spelling as used by Air4Thai, RTGS English).

Province matching uses this table instead of fuzzy matching: a fuzzy match sent Ranong to
Rayong and Pattaya to Pattani. A name that is not here is unknown, never a guess.
"""

from __future__ import annotations

import re

PROVINCES: list[tuple[str, str]] = [
    ("กรุงเทพฯ", "Bangkok"), ("กระบี่", "Krabi"), ("กาญจนบุรี", "Kanchanaburi"), ("กาฬสินธุ์", "Kalasin"),
    ("กำแพงเพชร", "Kamphaeng Phet"), ("ขอนแก่น", "Khon Kaen"), ("จันทบุรี", "Chanthaburi"),
    ("ฉะเชิงเทรา", "Chachoengsao"), ("ชลบุรี", "Chon Buri"), ("ชัยนาท", "Chai Nat"), ("ชัยภูมิ", "Chaiyaphum"),
    ("ชุมพร", "Chumphon"), ("เชียงราย", "Chiang Rai"), ("เชียงใหม่", "Chiang Mai"), ("ตรัง", "Trang"),
    ("ตราด", "Trat"), ("ตาก", "Tak"), ("นครนายก", "Nakhon Nayok"), ("นครปฐม", "Nakhon Pathom"),
    ("นครพนม", "Nakhon Phanom"), ("นครราชสีมา", "Nakhon Ratchasima"), ("นครศรีธรรมราช", "Nakhon Si Thammarat"),
    ("นครสวรรค์", "Nakhon Sawan"), ("นนทบุรี", "Nonthaburi"), ("นราธิวาส", "Narathiwat"), ("น่าน", "Nan"),
    ("บึงกาฬ", "Bueng Kan"), ("บุรีรัมย์", "Buri Ram"), ("ปทุมธานี", "Pathum Thani"),
    ("ประจวบคีรีขันธ์", "Prachuap Khiri Khan"), ("ปราจีนบุรี", "Prachin Buri"), ("ปัตตานี", "Pattani"),
    ("พระนครศรีอยุธยา", "Phra Nakhon Si Ayutthaya"), ("พะเยา", "Phayao"), ("พังงา", "Phang Nga"),
    ("พัทลุง", "Phatthalung"), ("พิจิตร", "Phichit"), ("พิษณุโลก", "Phitsanulok"), ("เพชรบุรี", "Phetchaburi"),
    ("เพชรบูรณ์", "Phetchabun"), ("แพร่", "Phrae"), ("ภูเก็ต", "Phuket"), ("มหาสารคาม", "Maha Sarakham"),
    ("มุกดาหาร", "Mukdahan"), ("แม่ฮ่องสอน", "Mae Hong Son"), ("ยโสธร", "Yasothon"), ("ยะลา", "Yala"),
    ("ร้อยเอ็ด", "Roi Et"), ("ระนอง", "Ranong"), ("ระยอง", "Rayong"), ("ราชบุรี", "Ratchaburi"),
    ("ลพบุรี", "Lop Buri"), ("ลำปาง", "Lampang"), ("ลำพูน", "Lamphun"), ("เลย", "Loei"),
    ("ศรีสะเกษ", "Si Sa Ket"), ("สกลนคร", "Sakon Nakhon"), ("สงขลา", "Songkhla"), ("สตูล", "Satun"),
    ("สมุทรปราการ", "Samut Prakan"), ("สมุทรสงคราม", "Samut Songkhram"), ("สมุทรสาคร", "Samut Sakhon"),
    ("สระแก้ว", "Sa Kaeo"), ("สระบุรี", "Saraburi"), ("สิงห์บุรี", "Sing Buri"), ("สุโขทัย", "Sukhothai"),
    ("สุพรรณบุรี", "Suphan Buri"), ("สุราษฎร์ธานี", "Surat Thani"), ("สุรินทร์", "Surin"), ("หนองคาย", "Nong Khai"),
    ("หนองบัวลำภู", "Nong Bua Lam Phu"), ("อ่างทอง", "Ang Thong"), ("อำนาจเจริญ", "Amnat Charoen"),
    ("อุดรธานี", "Udon Thani"), ("อุตรดิตถ์", "Uttaradit"), ("อุทัยธานี", "Uthai Thani"),
    ("อุบลราชธานี", "Ubon Ratchathani"),
]

# Informal names, big cities and spellings seen in the source data -> Thai name above.
ALIASES: dict[str, str] = {
    "กรุงเทพ": "กรุงเทพฯ", "กรุงเทพมหานคร": "กรุงเทพฯ", "กทม": "กรุงเทพฯ", "กทม.": "กรุงเทพฯ",
    "bkk": "กรุงเทพฯ", "bangkok metropolis": "กรุงเทพฯ", "krung thep": "กรุงเทพฯ",
    "โคราช": "นครราชสีมา", "korat": "นครราชสีมา", "khorat": "นครราชสีมา",
    "pattaya": "ชลบุรี", "พัทยา": "ชลบุรี", "hat yai": "สงขลา", "หาดใหญ่": "สงขลา",
    "mae sot": "ตาก", "แม่สอด": "ตาก",
    "ayutthaya": "พระนครศรีอยุธยา", "อยุธยา": "พระนครศรีอยุธยา", "กรุงศรีอยุธยา": "พระนครศรีอยุธยา",
    "ประจวบคิรีขันธ์": "ประจวบคีรีขันธ์", "ประจวบ": "ประจวบคีรีขันธ์", "prachuap": "ประจวบคีรีขันธ์",
    "pattanee": "ปัตตานี", "suphun buri": "สุพรรณบุรี", "si saket": "ศรีสะเกษ",
    "phang-nga": "พังงา", "hua hin": "ประจวบคีรีขันธ์", "หัวหิน": "ประจวบคีรีขันธ์",
}

_ABOVE_BELOW = set("ัิีึืฺุู็")  # vowels written above/below
_TONE = set("่้๊๋์ํ๎")                     # tone marks, thanthakhat


def _fix_mark_order(s: str) -> str:
    """Put an above/below vowel before a tone mark ('ธ์ุ' -> 'ธุ์'): the two orders render the same."""
    out = list(s)
    for i in range(len(out) - 1):
        if out[i] in _TONE and out[i + 1] in _ABOVE_BELOW:
            out[i], out[i + 1] = out[i + 1], out[i]
    return "".join(out)


def normalize(name: str) -> str:
    """Matching key: Thai mark order fixed, prefixes like จังหวัด/Province dropped, no spaces or case."""
    s = _fix_mark_order(str(name)).strip().lower()
    s = re.sub(r"^(จังหวัด|จ\.)\s*|\b(province|changwat)\b", "", s)
    return re.sub(r"[\s\-_.']", "", s)


_LOOKUP: dict[str, str] = {}
for _th, _en in PROVINCES:
    _LOOKUP[normalize(_th)] = _th
    _LOOKUP[normalize(_en)] = _th
for _alias, _th in ALIASES.items():
    _LOOKUP[normalize(_alias)] = _th

ENGLISH = dict(PROVINCES)


def canonical(name: str) -> str | None:
    """Thai province name from the table for any known spelling, else None."""
    return _LOOKUP.get(normalize(name))
