"""How long the core and the driver wait, in one place.

Timeouts are upper limits of waits for something to appear; pauses are for the
person watching, or for the page to finish drawing.
"""

# timeouts, milliseconds
ELEMENT_MS = 8000          # an element the core is about to use
NAVIGATION_MS = 10000      # a page predicate, unless said otherwise
LOGIN_MS = 30000
NEW_FORM_MS = 20000        # the first opening of the form loads the record layout
RECORD_MS = 20000          # a contact opened from the duplicate dialog
SAVE_MS = 25000            # past this the screen is judged as it is
SEARCH_MS = 8000           # the list redrawn with search results
LEAVE_MS = 3000            # "leave without saving?" appearing, the form or a dialog closing
SUGGESTION_MS = 4000       # autocomplete of a link field
NETWORK_IDLE_MS = 5000

# pauses after the page reacted, milliseconds
SETTLE_MS = 600
SHORT_SETTLE_MS = 300      # after picking a suggestion or opening the new form
TYPED_SETTLE_MS = 250      # after typing values

# what the viewer sees
TYPE_DELAY_MS = 28         # per character: slow enough to watch the typing
CLICK_HIGHLIGHT_S = 0.45   # frame shown before a click
NAV_HIGHLIGHT_S = 1.0      # ...on a step of a path, so that the eye can follow it
MENTION_HOLD_S = 1.0       # a typed conversation: how long a sentence keeps its frames
MENTION_TTL_MS = 2500      # ...and there the last ones fade after this
SPEECH_FRAME_MAX_MS = 15000  # voice: frames go with their sentence; this only if the page falls silent
FIELD_HIGHLIGHT_S = 0.25   # frame shown before typing into a field
FRAME_TTL_MS = 2500        # a frame that nothing replaces disappears
POINT_HOLD_S = 1.4         # one item of a walk through a list
POINT_EXTRA_MS = 400       # ...its frame outlives the hold a little
POINT_TOGETHER_EXTRA_MS = 3000

# the screencast to the demo page: Chromium pushes up to 50 frames a second, 60 KB each
FRAME_MIN_S = 0.1

# voice: before what cannot be undone, this long without a sound or a word from the user
SAVE_QUIET_S = 1.2
# the microphone counts as speech above this (16-bit RMS), and above the noise floor times this,
# for this many 40 ms chunks in a row; the floor creeps up by this factor per chunk
SPEECH_RMS = 500
SPEECH_OVER_FLOOR = 3
SPEECH_CHUNKS = 3
FLOOR_RISE = 1.01

# the page reports what it has played about ten times a second
PLAYED_REPORT_S = 1.0        # after an interruption, how long to wait for the page's last report
