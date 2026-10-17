import html
import re

import bleach
import markdown


def render_notes(text):
    # Escape math before Markdown so underscores/backslashes survive for the math renderer.
    math = []

    def hold(match):
        math.append(html.escape(match.group(0)))
        return f'NOTETAKERMATHPLACEHOLDER{len(math) - 1}END'

    protected = re.sub(r'\$\$[\s\S]+?\$\$|(?<!\\)\$[^\n$]+?(?<!\\)\$', hold, text)
    result = markdown.markdown(protected, extensions=['tables', 'fenced_code', 'sane_lists'])
    result = bleach.clean(result, tags={'p', 'h1', 'h2', 'h3', 'h4', 'h5', 'h6', 'strong', 'em',
        'ul', 'ol', 'li', 'blockquote', 'pre', 'code', 'table', 'thead', 'tbody', 'tr', 'td', 'th',
        'hr', 'br', 'a', 'sup', 'sub'}, attributes={'a': ['href', 'title']}, protocols=['https', 'http'], strip=True)
    for index, value in enumerate(math):
        result = result.replace(f'NOTETAKERMATHPLACEHOLDER{index}END', value)
    return result
