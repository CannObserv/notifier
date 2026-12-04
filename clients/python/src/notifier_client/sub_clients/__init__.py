"""Sub-clients for the notifier API.

Each sub-client is a thin facade over ``NotifierClient._request``, the one funnel.
They never own state; they hold a reference to the parent client.
"""
