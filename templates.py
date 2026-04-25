"""Shared rectangle templates used by the game, rhythm mode, and settings."""

RECT_W = 9   # default width for arcade mode

TEMPLATES = [
    {
        'name': 'Classic',
        'make': lambda w: [
            '+' + '-' * (w - 2) + '+',
            '|' + ' ' * (w - 2) + '|',
            '+' + '-' * (w - 2) + '+',
        ],
    },
    {
        'name': 'Double',
        'make': lambda w: [
            '╔' + '═' * (w - 2) + '╗',
            '║' + ' ' * (w - 2) + '║',
            '╚' + '═' * (w - 2) + '╝',
        ],
    },
    {
        'name': 'Rounded',
        'make': lambda w: [
            '╭' + '─' * (w - 2) + '╮',
            '│' + ' ' * (w - 2) + '│',
            '╰' + '─' * (w - 2) + '╯',
        ],
    },
    {
        'name': 'Solid',
        'make': lambda w: [
            '█' * w,
            '█' + ' ' * (w - 2) + '█',
            '█' * w,
        ],
    },
    {
        'name': 'Heavy',
        'make': lambda w: [
            '▓' * w,
            '▓' + ' ' * (w - 2) + '▓',
            '▓' * w,
        ],
    },
    {
        'name': 'Minimal',
        'make': lambda w: [
            '┌' + '─' * (w - 2) + '┐',
            '│' + ' ' * (w - 2) + '│',
            '└' + '─' * (w - 2) + '┘',
        ],
    },
    {
        'name': 'Slim',
        'make': lambda w: [
            '▄' * w,
            '▀' * w,
        ],
    },
    {
        'name': 'Retro',
        'make': lambda w: [
            '#' + '=' * (w - 2) + '#',
            '|' + ' ' * (w - 2) + '|',
            '#' + '=' * (w - 2) + '#',
        ],
    },
    {
        'name': 'Tall',
        'make': lambda w: [
            '╔' + '═' * (w - 2) + '╗',
            '║' + ' ' * (w - 2) + '║',
            '║' + '·' * (w - 2) + '║',
            '║' + ' ' * (w - 2) + '║',
            '╚' + '═' * (w - 2) + '╝',
        ],
    },
    {
        'name': 'Arrow',
        'make': lambda w: [
            ' ' + '▲' * (w - 2) + ' ',
            '█' + ' ' * (w - 2) + '█',
            '█' * w,
        ],
    },
]
