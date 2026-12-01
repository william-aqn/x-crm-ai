"""Trusted channel identifiers shared with the isolated Hindsight image."""
SOURCE_NAMES = {'telegram': 'Telegram', 'max': 'MAX'}
DOCUMENT_PREFIXES = tuple('workspace-' + code + '-' for code in SOURCE_NAMES)
