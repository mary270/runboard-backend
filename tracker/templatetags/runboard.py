"""Custom template tags and filters for RunBoard.

A template loads this library with {% load runboard %}. Django finds it because it is a
module in the templatetags package of an installed app, and the module name is the
library name. Each template that uses it must load it, even one that extends a template
that already did.

Three kinds are used here:

- A filter changes one value: {{ run.accuracy|percent }} or {{ value|percent:0 }}.
- A simple tag takes any arguments and returns a string: {% nav_link ... %}.
- An inclusion tag renders a small template with the values it returns:
  {% accuracy_badge run.accuracy %}.

Escaping: Django escapes what a filter or a simple tag returns, unless it is marked safe.
format_html() builds HTML safely: it escapes each value it inserts and marks the result
safe, so a run called <script> is shown as text, not run.
"""

from django import template
from django.urls import reverse
from django.utils.html import format_html
from django.utils.safestring import mark_safe

from ..managers import TOP_ACCURACY

register = template.Library()

# A run below the top threshold but at or above this accuracy (percent) counts as good.
GOOD_ACCURACY = 90.0

NAV_LINK_CLASSES = (
    'rounded-lg px-3 py-1.5 hover:bg-slate-100 aria-[current=page]:bg-indigo-600 '
    'aria-[current=page]:text-white dark:hover:bg-slate-800'
)


@register.filter
def percent(value, decimals=1):
    """Format a number as a percentage: 98.666 -> "98.7%", and with |percent:0 -> "99%".

    A missing value (None or an empty string) shows a dash. A filter should not raise an
    error in the middle of a page, so a value that is not a number gives an empty string.
    """
    if value is None or value == '':
        return '—'
    try:
        return f'{float(value):.{int(decimals)}f}%'
    except (TypeError, ValueError):
        return ''


@register.simple_tag(takes_context=True)
def nav_link(context, url_name, label, section):
    """A main navigation link, marked as the current page when its section is shown.

    takes_context=True passes the template's context first, so the tag can read
    nav_section, which the view sets with NavSectionMixin.
    """
    current = mark_safe(' aria-current="page"') if context.get('nav_section') == section else ''
    return format_html(
        '<a href="{}"{} class="{}">{}</a>', reverse(url_name), current, NAV_LINK_CLASSES, label
    )


@register.simple_tag(takes_context=True)
def url_with(context, **changes):
    """The current address's query string with some values changed.

    On /runs/?dataset=digits&page=1, {% url_with page=2 %} gives ?dataset=digits&page=2,
    so page links keep the filters. A value of None removes that parameter.

    The result is not marked safe, so Django escapes it: & becomes &amp;, which is what an
    href attribute needs.
    """
    params = context['request'].GET.copy()
    for key, value in changes.items():
        if value is None:
            params.pop(key, None)
        else:
            params[key] = value
    return f'?{params.urlencode()}'


@register.inclusion_tag('tracker/_accuracy_badge.html')
def accuracy_badge(accuracy):
    """A coloured pill for an accuracy: top (98% or more), good (90% or more), or low."""
    if accuracy is None:
        level = 'none'
    elif accuracy >= TOP_ACCURACY:
        level = 'top'
    elif accuracy >= GOOD_ACCURACY:
        level = 'good'
    else:
        level = 'low'
    return {
        'accuracy': accuracy,
        'level': level,
        'top_accuracy': TOP_ACCURACY,
        'good_accuracy': GOOD_ACCURACY,
    }
