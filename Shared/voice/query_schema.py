"""Strict argument contract for the read-only Family query."""
VIEWS = ('agenda', 'next', 'find', 'detail')
FIELDS = {
    'view': {'enum': list(VIEWS), 'description': 'agenda for dates, next ONLY if the user explicitly asks for next or earliest, find for named events without that qualifier, detail for a selected event.'},
    'start': {'description': 'today, tomorrow, weekday name, this_week, rest_of_week, next_week, YYYY-MM-DD or empty for default search. For weekends copy the exact words "this weekend" or "next weekend" from the user, never interchange them. following_weekend means the second option after clarification.'},
    'end': {'description': 'Inclusive final weekday or YYYY-MM-DD for an explicit range. Otherwise empty.'},
    'title': {'description': 'Only the requested words from an event title, e.g. dentist. Empty for all events.'},
    'after': {'description': 'London HH:MM inclusive, after_school if time unknown, or empty.'},
    'before': {'description': 'London HH:MM exclusive, or empty.'},
    'ref': {'description': 'Only for detail. Copy the exact ref from an event in this conversation. Otherwise empty.'},
}
PARAMETERS = {'type': 'object', 'properties': {k: {'type': 'string', **v} for k, v in FIELDS.items()},
              'required': list(FIELDS), 'additionalProperties': False}
