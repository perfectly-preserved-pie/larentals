import nh3


def strip_markup(text: str) -> str:
    """Strip markup while keeping pasted paragraphs readable.

    Keep paragraph tags through sanitization so only parsed tags become
    boundaries. Retain script and style text to match existing stored reports.
    """
    cleaned = nh3.clean(text, tags={"p"}, attributes={}, clean_content_tags=set())
    return cleaned.replace("</p><p>", "\n").replace("<p>", "\n").replace("</p>", "\n").strip("\n")
