"""Fixed, content-free client-side input challenge for a reviewed native RDP job.

No network, injection, arbitrary command or persistence. Only actual local
event handlers may advance the state in the GTK surface. The per-step markers
are observations for an independent browser compositor, not authentication.
"""
from hashlib import sha256
import math
import re

PHASES = ("pointer", "click", "drag", "scroll", "keyboard", "complete")
LEFT = (.25, .5)
RIGHT = (.75, .5)
ARM = (.5, .5)

# One shared physical surface clock for GTK and the browser exercise.
HARD_SECONDS = 45
FINAL_SECONDS = 4
READY_SECONDS = 3
FUNCTIONAL_SECONDS = HARD_SECONDS - FINAL_SECONDS - READY_SECONDS


def markers(seed):
    if not isinstance(seed,str) or not re.fullmatch(r"[a-f0-9]{64}",seed):
        raise ValueError("Invalid input qualification challenge")
    result=[]
    for phase in PHASES:
        # Distinct and nonuniform across every step, including after keyboard.
        for retry in range(256):
            digest=sha256(f"clientflow-rdp-input-v1:{seed}:{phase}:{retry}".encode("ascii")).digest()
            marker=format(int.from_bytes(digest[:3],"big"),"024b")
            if 6<=marker.count("1")<=18 and marker not in result:
                result.append(marker)
                break
        else:
            raise ValueError("Unable to derive visual challenge")
    return tuple(result)


def pointer_arm_marker(seed):
    """Independent, seed-bound synchronization checkpoint, not a gesture PASS."""
    existing = markers(seed)
    for retry in range(256):
        digest = sha256(f"clientflow-rdp-input-v1:{seed}:pointer-armed:{retry}".encode("ascii")).digest()
        marker = format(int.from_bytes(digest[:3], "big"), "024b")
        if 6 <= marker.count("1") <= 18 and marker not in existing:
            return marker
    raise ValueError("Unable to derive pointer-arm checkpoint")



def pointer_position_markers(seed):
    """Independent readiness codes; never gesture or release acceptance codes."""
    used = set(markers(seed)) | {pointer_arm_marker(seed)}
    result = {}
    for position in ("idle", "right", "center"):
        for retry in range(256):
            digest = sha256(f"clientflow-rdp-position-v1:{seed}:{position}:{retry}".encode("ascii")).digest()
            code = format(int.from_bytes(digest[:3], "big"), "024b")
            if 6 <= code.count("1") <= 18 and code not in used:
                used.add(code)
                result[position] = code
                break
        else:
            raise ValueError("Unable to derive pointer position checkpoint")
    return result


def point(x,y):
    if (type(x) not in (int,float) or type(y) not in (int,float)
            or not math.isfinite(x) or not math.isfinite(y)
            or not 0<=x<=1 or not 0<=y<=1):
        return None
    return (x,y)


def near(value,target):
    return value is not None and abs(value[0]-target[0])<=.045 and abs(value[1]-target[1])<=.09


class InitialPaint:
    """Local initial marker draw and same-frame paint completion, not RDP proof."""
    def __init__(self, marker):
        self.marker = marker
        self.reset()

    def reset(self):
        self.drawn_frame = None
        self.painted = False

    def draw_completed(self, frame, marker):
        if type(frame) is not int or frame < 0:
            raise ValueError("Invalid challenge paint frame")
        self.drawn_frame = frame if marker == self.marker else None
        self.painted = False

    def after_paint(self, frame):
        if type(frame) is int and self.drawn_frame is not None and frame == self.drawn_frame:
            self.painted = True


class InputChallenge:
    """Requires ordered actual local gestures, never a remote 'step passed' flag."""

    def __init__(self,seed):
        self._markers=markers(seed)
        self._arm_marker=pointer_arm_marker(seed)
        self._position_markers=pointer_position_markers(seed)
        self._approach_right=False
        self._phase=0
        self._pressed=False
        self._drag_origin=None
        self._drag_crossed=False
        self._key_pressed=False
        self._position=None
        self._pointer_armed=False

    @property
    def phase(self):
        return PHASES[self._phase]

    @property
    def marker(self):
        if self.phase == "pointer" and self._pointer_armed:
            return self._arm_marker
        return self._markers[self._phase]

    @property
    def pointer_marker(self):
        # Auxiliary bands leave the original presentation and all six gesture
        # markers intact. Only actual local events set this readiness state.
        if self.phase != "pointer" or self._pointer_armed:
            return None
        target = "right" if self._approach_right and near(self._position, RIGHT) else (
            "center" if self._approach_right and near(self._position, ARM) else "idle")
        return self._position_markers[target]

    def _advance(self):
        if self.phase=="complete":
            return False
        self._phase+=1
        self._approach_right=False
        self._pointer_armed=False
        self._pressed=False
        self._drag_origin=None
        self._drag_crossed=False
        self._key_pressed=False
        return True

    def motion(self,x,y):
        self._position=point(x,y)
        # Mapping/focus and unsolicited motion must not consume the initial
        # presentation marker. A real rightward arrival followed by a real
        # center arrival establishes readiness, never a gesture PASS.
        if self.phase=="pointer":
            if self._pointer_armed:
                if near(self._position,LEFT):
                    return self._advance()
            else:
                if self._position is None:
                    self._approach_right=False
                elif near(self._position,RIGHT):
                    self._approach_right=True
                if not near(self._position,ARM):
                    self._pressed=False
        return False

    def leave(self):
        self._approach_right=False
        self._position=None
        self._pointer_armed=False
        self._pressed=False
        self._drag_origin=None
        self._drag_crossed=False
        self._key_pressed=False

    def click_press(self,x,y,count):
        if self.phase=="pointer":
            # A second press revokes previous arming. A button event cannot
            # itself establish position: the local motion callback must have
            # observed the ordered arrival at the original neutral target.
            if self._pointer_armed:
                self._approach_right=False
            self._pointer_armed=False
            self._pressed=(self._approach_right and near(self._position,ARM)
                           and type(count) is int and count==1 and near(point(x,y),ARM))
            if not self._pressed:
                self._approach_right=False
        elif self.phase=="click":
            self._pressed=(type(count) is int and count==1 and near(point(x,y),LEFT))
        return False

    def click_release(self,x,y,count):
        if self.phase=="pointer":
            pressed,self._pressed=self._pressed,False
            self._pointer_armed=(pressed and self._approach_right and near(self._position,ARM)
                                 and type(count) is int and count==1 and near(point(x,y),ARM))
            if not self._pointer_armed:
                self._approach_right=False
            # Arming exposes a separate checkpoint but never advances the
            # pointer phase or awards a gesture. A real motion must follow.
            return False
        if self.phase!="click":
            return False
        pressed,self._pressed=self._pressed,False
        if pressed and type(count) is int and count==1 and near(point(x,y),LEFT):
            return self._advance()
        return False

    def drag_begin(self,x,y):
        value=point(x,y)
        if self.phase=="drag":
            self._drag_origin=value if near(value,LEFT) else None
            self._drag_crossed=False
        return False

    def drag_update(self,dx,dy):
        if self.phase!="drag" or self._drag_origin is None:
            return False
        if (type(dx) not in (int,float) or type(dy) not in (int,float)
                or not math.isfinite(dx) or not math.isfinite(dy)):
            self._drag_origin=None
            return False
        current=point(self._drag_origin[0]+dx,self._drag_origin[1]+dy)
        if current is None or abs(current[1]-LEFT[1])>.12:
            self._drag_origin=None
        elif .42<=current[0]<=.58:
            self._drag_crossed=True
        return False

    def drag_end(self,dx,dy):
        if self.phase!="drag" or self._drag_origin is None:
            return False
        origin=self._drag_origin
        self.drag_update(dx,dy)
        valid=self._drag_origin is not None and self._drag_crossed
        self._drag_origin=None
        self._drag_crossed=False
        if valid and near(point(origin[0]+dx,origin[1]+dy),RIGHT):
            self._position=point(origin[0]+dx,origin[1]+dy)
            return self._advance()
        return False

    def scroll(self,dx,dy):
        if (self.phase=="scroll" and near(self._position,RIGHT)
                and type(dx) in (int,float) and type(dy) in (int,float)
                and math.isfinite(dx) and math.isfinite(dy)
                and 0<dy<=20 and abs(dx)<.1):
            return self._advance()
        return False

    def key_press(self,space,unmodified):
        if self.phase=="keyboard":
            self._key_pressed=(space is True and unmodified is True)
        return False

    def key_release(self,space,unmodified):
        if self.phase!="keyboard":
            return False
        pressed,self._key_pressed=self._key_pressed,False
        if pressed and space is True and unmodified is True:
            return self._advance()
        return False
