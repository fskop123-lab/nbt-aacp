"""Which BMW screen is this, and does CarPlay / Android Auto run on it? Only knowledge, nothing here talks to a car.

look_up() takes what the owner reads off iDrive (Menu > Navigation > OPTION > Navigation system version) and answers in
plain words. What it says about an NBT version is what owners reported to valinet: docs/COMPATIBILITY.md of
valinet/nbt-aacp, state SEEN. Update the table from there, with that date. What is said about the other generations has
its sources in docs/companion/COMPATIBILITY.md.
"""
import re
from collections import namedtuple

SEEN = '2026-12-24'
# NBT software somebody reported on: works 'yes' or 'partly'; sound: "Legacy (F6)" was needed for music
YES, F6, PARTLY = 'yes', 'f6', 'partly'
NBT = {
    'O16255A': YES, 'N16094A': YES, 'M16044A': YES, 'M15392A': YES, 'L15325B': YES, 'L15184A': YES, 'L15181A': YES,
    'K15072A': YES, 'L14472A': YES, 'I14472A': YES, 'I14375A': YES, 'I14275A': YES, 'L14275A': YES, 'H14202A': YES,
    'H14174A': YES, 'H14163B': YES, 'G14024I': YES, 'B13322A': F6, 'B13222A': YES, 'B13185A': F6,
    'D12505I': PARTLY, 'C12341I': PARTLY, 'A12201I': PARTLY,
}
ALPINE = ('ALB095', 'ALB1166', 'N135675')

# key: 'nbt', 'cic', 'evo', 'other' or '' (not known); good: True (this app is for it), None (cannot tell), False
Answer = namedtuple('Answer', 'key good title text')

# The three families as tabs of the window: (key, name, years, how to tell, what there is for it)
FAMILIES = [
    ('nbt', 'NBT', 'iDrive 4, about 2012-2016',
     'The map name has NEXT in it, and the last line starts with NBT_.',
     'This app is for it.'),
    ('cic', 'CIC', 'iDrive 3, about 2009-2013',
     'The map name has PREMIUM in it.',
     'Not in this app yet. Other free projects bring CarPlay and Android Auto to the CIC with the wide screen, from a '
     'USB stick. They are experimental too, and need some preparation.'),
    ('evo', 'NBT Evo', 'iDrive 5 and 6, about 2015-2020',
     'The map name has EVO in it.',
     'Not in this app. Many of these cars can have CarPlay from BMW itself: ask a dealer, or look in the '
     'ConnectedDrive store.'),
]

WHERE = 'Menu > Navigation > OPTION > Navigation system version'
F6_HINT = ('If there is no music at first: in the CarPlay / Android Auto settings choose Sound > Playback method > Legacy '
           '(F6), then restart iDrive.')


def family(key):
    return next(f for f in FAMILIES if f[0] == key)


def look_up(text):
    """The Answer for what somebody typed: a version (NBT_O16255A, o16255a), a map name, or the name of a generation."""
    said = ' '.join(re.sub(r'[^0-9A-Z_]+', ' ', text.upper()).split())
    if not said:
        return Answer('', None, '', '')
    if re.search(r'EVO|\bID ?[56]\b|IDRIVE ?[56]\b', said):
        return Answer('evo', False, 'This looks like an NBT Evo', family('evo')[4])
    if re.search(r'\bCIC|PREMIUM', said):
        return Answer('cic', False, 'This looks like a CIC', family('cic')[4])
    if re.search(r'\b(MOTION|MOVE|ROUTE|WAY|ENTRY\w*|CHAMP\w*|CCC|MGU|LIVE|PROFESSIONAL|BUSINESS)\b', said) and 'NEXT' not in said:
        return Answer('other', False, 'Not an original NBT',
                      'This app only works on the NBT, where the map name has NEXT in it. Do not install it on this car.')
    if any(re.search(r'(\b|_)%s\b' % a, said) for a in ALPINE):
        return Answer('nbt', True, 'Yes, this should work',
                      'An NBT made by Alpine. Two owners reported it working so far, so you would be one of the first.')
    version = re.search(r'(?:(NBT)[_ ]*|\b)([A-Z])(\d\d)(\d{3})([A-Z])\b', said)
    if version:
        name, year = ''.join(version.groups()[1:]), 2000 + int(version.group(3))
        if not version.group(1) and 'NEXT' not in said:         # other head units count their versions the same way
            return Answer('nbt', None, 'Does the line start with NBT_ ?', 'If it does, type all of it: NBT_%s. If there is '
                          'something else in front, this is not an original NBT: do not install.' % name)
        known = NBT.get(name)
        if known == PARTLY or year <= 2012:
            return Answer('nbt', True, 'Partly', 'NBT software of 2012. Owners report picture, calls, Siri and navigation '
                          'voice working, but no music from the phone, and the iDrive controller needs a change by hand.')
        if known:
            return Answer('nbt', True, 'Yes, this works', 'Owners reported %s working.%s' % (
                name, ' ' + F6_HINT if known == F6 else ''))
        if 2013 <= year <= 2017:
            return Answer('nbt', True, 'Most likely yes', 'Nobody has reported on %s yet, but NBT software of %d works for '
                          'others.%s' % (name, year, ' ' + F6_HINT if year == 2013 else ''))
        return unknown()
    if re.search(r'\bNEXT\b|(\b|_)NBT\b|\bIDRIVE ?4\b|\bID4\b', said):
        return Answer('nbt', True, 'Right screen', 'That is an original NBT. Type the last line of that page too, it starts '
                      'with NBT_: then you see whether your version was reported.')
    return unknown()


def unknown():
    return Answer('', None, 'Not recognised', 'Type it as it is on the screen, for example NBT_O16255A. If yours looks '
                  'different, it is probably not an NBT: do not install.')
