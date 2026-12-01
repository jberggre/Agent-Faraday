"""A license file is open only when it is exactly an open license."""
from __future__ import annotations

from pathlib import Path

import pytest

from faraday_ops import licenses

MIT = """MIT License

Copyright (c) 2026 Acme, Inc. and others
All rights reserved.

Permission is hereby granted, free of charge, to any person obtaining a copy
of this software and associated documentation files (the "Software"), to deal
in the Software without restriction, including without limitation the rights
to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
copies of the Software, and to permit persons to whom the Software is
furnished to do so, subject to the following conditions:

The above copyright notice and this permission notice shall be included in all
copies or substantial portions of the Software.

THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
SOFTWARE.
"""
ISC = """Copyright (c) 2026 Acme

Permission to use, copy, modify, and/or distribute this software for any purpose with or without fee is hereby granted,
provided that the above copyright notice and this permission notice appear in all copies.

THE SOFTWARE IS PROVIDED "AS IS" AND THE AUTHOR DISCLAIMS ALL WARRANTIES WITH REGARD TO THIS SOFTWARE INCLUDING ALL
IMPLIED WARRANTIES OF MERCHANTABILITY AND FITNESS. IN NO EVENT SHALL THE AUTHOR BE LIABLE FOR ANY SPECIAL, DIRECT,
INDIRECT, OR CONSEQUENTIAL DAMAGES OR ANY DAMAGES WHATSOEVER RESULTING FROM LOSS OF USE, DATA OR PROFITS, WHETHER IN AN
ACTION OF CONTRACT, NEGLIGENCE OR OTHER TORTIOUS ACTION, ARISING OUT OF OR IN CONNECTION WITH THE USE OR PERFORMANCE OF
THIS SOFTWARE.
"""
BSD2 = """Copyright (c) 2026, Acme
All rights reserved.

Redistribution and use in source and binary forms, with or without modification, are permitted provided that the
following conditions are met:

1. Redistributions of source code must retain the above copyright notice, this list of conditions and the following disclaimer.
2. Redistributions in binary form must reproduce the above copyright notice, this list of conditions and the following
   disclaimer in the documentation and/or other materials provided with the distribution.

THIS SOFTWARE IS PROVIDED BY THE COPYRIGHT HOLDERS AND CONTRIBUTORS "AS IS" AND ANY EXPRESS OR IMPLIED WARRANTIES,
INCLUDING, BUT NOT LIMITED TO, THE IMPLIED WARRANTIES OF MERCHANTABILITY AND FITNESS FOR A PARTICULAR PURPOSE ARE
DISCLAIMED. IN NO EVENT SHALL THE COPYRIGHT HOLDER OR CONTRIBUTORS BE LIABLE FOR ANY DIRECT, INDIRECT, INCIDENTAL,
SPECIAL, EXEMPLARY, OR CONSEQUENTIAL DAMAGES (INCLUDING, BUT NOT LIMITED TO, PROCUREMENT OF SUBSTITUTE GOODS OR
SERVICES; LOSS OF USE, DATA, OR PROFITS; OR BUSINESS INTERRUPTION) HOWEVER CAUSED AND ON ANY THEORY OF LIABILITY,
WHETHER IN CONTRACT, STRICT LIABILITY, OR TORT (INCLUDING NEGLIGENCE OR OTHERWISE) ARISING IN ANY WAY OUT OF THE USE OF
THIS SOFTWARE, EVEN IF ADVISED OF THE POSSIBILITY OF SUCH DAMAGE.
"""
BSD3 = BSD2.replace("THIS SOFTWARE IS PROVIDED BY", "3. Neither the name of Acme nor the names of its contributors may be used to endorse or "
                    "promote products derived from this software without specific prior written permission.\n\nTHIS SOFTWARE IS PROVIDED BY", 1)
OPEN = {"MIT": MIT, "ISC": ISC, "BSD-2-Clause": BSD2, "BSD-3-Clause": BSD3}


@pytest.mark.parametrize("name", list(OPEN))
def test_each_whole_license(name):
    assert licenses.name(OPEN[name]) == name
    assert licenses.name(OPEN[name].replace("\n", "\r\n").replace("Copyright (c) 2026", "\u00a9 2020-2026")) == name


@pytest.mark.parametrize("name", list(OPEN))
@pytest.mark.parametrize("more", [
    "The Software shall be used for Good, not Evil.", "Commons Clause: you may not sell the software.", "For non-commercial use only.",
    "x", "This product bundles other software under the GPL.",
])
def test_anything_added_makes_it_unknown(name, more):
    text = OPEN[name]
    assert licenses.name(f"{text}\n{more}\n") == "" and licenses.name(f"{more}\n{text}") == ""
    half = len(text) // 2
    cut = text.index(" ", half)
    assert licenses.name(f"{text[:cut]} {more} {text[cut:]}") == ""


@pytest.mark.parametrize("line", [
    "Copyright (c) 2026 Acme. You may not use this commercially.", "Copyright (c) Acme, except as licensed", "(c) Acme. Only for customers.",
    "Copyright (c) " + "Acme " * 60,
])
def test_a_condition_cannot_hide_in_a_copyright_line(line):
    assert licenses.name(MIT.replace("Copyright (c) 2026 Acme, Inc. and others", line)) == ""


@pytest.mark.parametrize("name", list(OPEN))
def test_a_part_left_out_makes_it_unknown(name):
    assert licenses.name(OPEN[name][: int(len(OPEN[name]) * 0.8)]) == ""


@pytest.mark.parametrize("text", [
    "", "MIT", "All rights reserved.", "GNU GENERAL PUBLIC LICENSE Version 3", MIT + BSD2, f"Our license.\n\nThird parties:\n{MIT}",
    "a" * (licenses.MAX_CHARS + 1), None, 7,
])
def test_the_rest_is_unknown(text):
    assert licenses.name(text) == ""


@pytest.mark.skipif(not Path("/usr/share/common-licenses/Apache-2.0").is_file(), reason="no copy of it here")
def test_apache_with_and_without_its_appendix():
    text = Path("/usr/share/common-licenses/Apache-2.0").read_text(encoding="utf-8")
    assert licenses.name(text) == "Apache-2.0"
    assert licenses.name(text.replace("[yyyy] [name of copyright owner]", "2026 Acme")) == "Apache-2.0"
    assert licenses.name(text[: text.index("APPENDIX")]) == "Apache-2.0"
    assert licenses.name(text + "\nCommons Clause") == "" and licenses.name(text.replace("perpetual", "temporary", 1)) == ""


def test_no_text_takes_long():
    import time

    began = time.monotonic()
    for start in ("permission to use copy modify and or distribute ", "redistribution and use in source and binary forms "):
        licenses.name(start + "the a " * 9000)
    assert time.monotonic() - began < 1
