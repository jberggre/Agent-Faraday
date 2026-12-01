"""Which open license a license file is, when it is exactly that license and nothing else.

Compared word by word over the whole file: an extra condition, a second license or a missing part makes it
unknown, and unknown counts as closed.
"""
from __future__ import annotations

import hashlib
import re

MAX_CHARS = 60_000

_NOTICE = re.compile(r"^\W{0,4}(?:copyright\b|\(c\)|©)", re.I)
_TERMS = re.compile(r"licen[cs]e|permi|\bmay\b|\bnot\b|except|commercial|provided|must|only|restrict|prohibit|grant", re.I)

_WHO = r"(?:the )?(?:[a-z0-9]+ ){0,14}?"
_MIT = (
    r"(?:(?:the )?(?:mit|expat) license(?: mit)? )?"
    "permission is hereby granted free of charge to any person obtaining a copy of this software and associated "
    "documentation files the software to deal in the software without restriction including without limitation the "
    "rights to use copy modify merge publish distribute sublicense and or sell copies of the software and to permit "
    "persons to whom the software is furnished to do so subject to the following conditions the above copyright notice "
    "and this permission notice(?: including the next paragraph)? shall be included in all copies or substantial "
    "portions of the software the software is provided as is without warranty of any kind express or implied including "
    "but not limited to the warranties of merchantability fitness for a particular purpose and non ?infringement in no "
    "event shall the authors or copyright holders be liable for any claim damages or other liability whether in an "
    "action of contract tort or otherwise arising from out of or in connection with the software or the use or other "
    "dealings in the software"
)
_ISC = (
    r"(?:(?:the )?isc license(?: isc)? )?"
    "permission to use copy modify and or distribute this software for any purpose with or without fee is hereby granted "
    "provided that the above copyright notice and this permission notice appear in all copies the software is provided "
    f"as is and {_WHO}disclaims? all warranties with regard to this software including all implied warranties of "
    f"merchantability and fitness in no event shall {_WHO}be liable for any special direct indirect or consequential "
    "damages or any damages whatsoever resulting from loss of use data or profits whether in an action of contract "
    "negligence or other tortious action arising out of or in connection with the use or performance of this software"
)
_BSD_HEAD = (
    r"(?:(?:the )?(?:new |modified |simplified )?bsd(?: [23] clause)?(?: new or revised| simplified)? license )?"
    "redistribution and use in source and binary forms with or without modification are permitted provided that the "
    r"following conditions are met (?:1 |a )?redistributions of source code must retain the above copyright notice this "
    r"list of conditions and the following disclaimer (?:2 |b )?redistributions in binary form must reproduce the above "
    "copyright notice this list of conditions and the following disclaimer in the documentation and or other materials "
    "provided with the distribution "
)
_BSD_NAME = (
    rf"(?:3 |c )?neither the name of {_WHO}nor the names of {_WHO}contributors may be used to endorse or promote products "
    "derived from this software without specific prior written permission "
)
_BSD_TAIL = (
    f"this software is provided by {_WHO}as is and any express or implied warranties including but not limited to the "
    "implied warranties of merchantability and fitness for a particular purpose are disclaimed in no event shall "
    f"{_WHO}be liable for any direct indirect incidental special exemplary or consequential damages including but not "
    "limited to procurement of substitute goods or services loss of use data or profits or business interruption however "
    "caused and on any theory of liability whether in contract strict liability or tort including negligence or otherwise "
    "arising in any way out of the use of this software even if advised of the possibility of such damage"
)
_FORMS = (
    ("MIT", re.compile(_MIT)), ("ISC", re.compile(_ISC)),
    ("BSD-3-Clause", re.compile(_BSD_HEAD + _BSD_NAME + _BSD_TAIL)), ("BSD-2-Clause", re.compile(_BSD_HEAD + _BSD_TAIL)),
)
# The words of the Apache License 2.0, with its appendix and without.
_APACHE = frozenset(
    {
        "092efbcaa3db453f4cef907b74bd3538206491839eee7e48db85408d6e0b93c6",
        "154b794f5bc24347924181093c86666feee4a4199fd51d9e78c35ba193a8256b",
        "1971ee986392def9348576788e5e20f62acfcf52b830adb81feeab47016f8a8e",
        "535f9758ad095b3d42bf777cf8f6ed7e29f42477ee14203bd1a05a307de974f8",
        "7a7adc051229f91c58311448193420859563d75e1b64a460342bb901a6ecd921",
        "c5d1d6fa29b73f0492866d797b33051f49a6067f57bfc2565e80fa9004fddb51",
    }
)


def words(text: str) -> str:
    """The file's words, without the lines that only say who holds the copyright."""
    kept = []
    for line in text[: MAX_CHARS + 1].splitlines():
        said = line.strip()
        if _NOTICE.match(said) and len(said) <= 160 and not _TERMS.search(said):
            continue
        if re.fullmatch(r"all rights reserved\W*", said, re.I):
            continue
        kept.append(said)
    plain = " ".join(kept).casefold().replace("’", "'").replace("'", "")
    return " ".join(re.findall(r"[^\W_]+", plain))


def name(text: str) -> str:
    """MIT, ISC, BSD-2-Clause, BSD-3-Clause, Apache-2.0, or ''."""
    if not isinstance(text, str) or len(text) > MAX_CHARS:
        return ""
    said = words(text)
    if hashlib.sha256(said.encode("utf-8")).hexdigest() in _APACHE:
        return "Apache-2.0"
    return next((label for label, form in _FORMS if form.fullmatch(said)), "")
