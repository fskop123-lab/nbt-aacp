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

# The kinds of screens the window explains: (key, name, years, how to tell, in short, what there is for it)
FAMILIES = [
    ('nbt', 'NBT', 'iDrive 4, about 2012-2016', 'NEXT in the map name, or a line that starts with NBT_.', 'This app is for it.', ''),
    ('cic', 'CIC', 'iDrive 3, about 2009-2013', 'PREMIUM in the map name.', 'Not in this app yet.',
     'Not in this app yet. With the wide screen, other free projects bring CarPlay and Android Auto from a USB stick: '
     'very new, and they need some preparation. With the small 6.5" screen it is not possible.'),
    ('evo', 'NBT Evo', 'iDrive 5 and 6, about 2014-2020', 'EVO in the map name, or a line that starts with NBTevo_.',
     'Not in this app.',
     'Not in this app. Many of these cars can have CarPlay from BMW itself: ask a dealer, or look in the ConnectedDrive '
     'store.'),
    ('other', 'All others', '', 'ROUTE, WAY, MOTION, MOVE or LIVE in the map name.', 'Not in this app.', ''),
]

# Map names of the other head units: (word, what it is, what there is for it)
OTHERS = [
    ('WAY', 'This looks like an EntryNav2', 'Another head unit than the NBT. There are other free projects for it, this app '
     'does not work on it.'),
    ('ROUTE', 'This looks like an EntryNav', 'Another head unit than the NBT. As far as we know nobody has CarPlay or Android '
     'Auto running on it yet.'),
    (r'MOTION|MOVE|CIC ?MID|CHAMP\w*', 'This looks like the small CIC', 'The one with the 6.5" screen. It cannot show video, so CarPlay '
     'and Android Auto are not possible on it.'),
    ('LIVE|MGU|ID ?[78]|IDRIVE ?[78]', 'This looks like iDrive 7 or newer', 'Many of these cars have CarPlay and Android Auto '
     'from BMW already. This app does not work on them.'),
    ('CCC|M ?ASK', 'This is an older iDrive', 'We know of no free project for it. This app does not work on it.'),
    (r'ENTRY\w*|PROFESSIONAL|BUSINESS', 'Not an original NBT', 'This app only works on the NBT, where the map name has NEXT in '
     'it. Do not install it on this car.'),
]

WHERE = 'Menu > Navigation > OPTION > Navigation system version'
F6_HINT = ('If there is no music at first: in the CarPlay / Android Auto settings choose Sound > Playback method > Legacy '
           '(F6), then restart iDrive.')


def family(key):
    return next(f for f in FAMILIES if f[0] == key)


def look_up(text):
    """The Answer for what somebody typed: a version (NBT_O16255A, o16255a), a map name, or the name of a generation."""
    said = ' '.join(re.sub(r'[^0-9A-Z_]+', ' ', text.upper()).split())
    said = re.sub(r'\bI ?DRIVE ?(?:V(?:ERSION)? ?)?(?=\d)', 'IDRIVE ', said)      # i-Drive 6, iDrive v6
    if not said:
        return Answer('', None, '', '')
    if re.search(r'EVO|\bID ?[56]\b|IDRIVE ?[56]\b|NBT[ _]?2(?!\d)', said):         # HU_NBT2 is BMW's name for it
        return Answer('evo', False, 'This looks like an NBT Evo', family('evo')[5])
    if re.search(r'\bCIC(?! ?MID)|PREMIUM|IDRIVE ?3\b|\bID ?3\b', said):
        return Answer('cic', False, 'This looks like a CIC', family('cic')[5])
    if 'NEXT' not in said:
        for words, title, text_ in OTHERS:
            if re.search(r'\b(%s)\b' % words, said):
                return Answer('other', False, title, text_)
    if any(re.search(r'(\b|_)%s\b' % a, said) for a in ALPINE):
        return Answer('nbt', True, 'Yes, this should work',
                      'An NBT made by Alpine. Two owners reported it working so far, so you would be one of the first.')
    version = re.search(r'(?:(NBT)[_ ]*|\b)([A-Z0])(\d\d)(\d{3})([A-Z])\b', said)
    if version:
        said = said[:version.start(2)] + version.group(2).replace('0', 'O') + said[version.end(2):]      # a zero for the O
        version = re.search(r'(?:(NBT)[_ ]*|\b)([A-Z])(\d\d)(\d{3})([A-Z])\b', said)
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
    if re.search(r'\bNEXT\b', said):
        return Answer('nbt', True, 'Right screen', 'That is an original NBT. Type the last line of that page too, it starts '
                      'with NBT_: then you see whether your version was reported.')
    if re.search(r'(\b|_)NBT\b|\bIDRIVE ?4\b|\bID ?4\b', said):             # early NBT Evo are called and look like that too
        return Answer('nbt', None, 'Most likely an NBT', 'But some NBT Evo go by that name too, and this app is not for '
                      'those. Type the last line of that page: it has to start with NBT_.')
    return unknown()


def unknown():
    return Answer('', None, 'Not recognised', 'Type it as it is on the screen, for example NBT_O16255A. If yours looks '
                  'different, it is probably not an NBT: do not install.')
