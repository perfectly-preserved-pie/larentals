from functions.input_text import strip_markup


def test_pasted_paragraphs():
    """Keep a line break between paragraphs even when they carry attributes.

    The report form stores this text directly after trimming whitespace.
    """
    assert strip_markup('<p>A</p><p class="detail"><b>B</b></p>') == "A\nB"
