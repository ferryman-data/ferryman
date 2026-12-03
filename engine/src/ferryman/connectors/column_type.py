import re
from dataclasses import dataclass, replace
from functools import lru_cache

# A type as a source names a built-in one (SourceSchema's canonical Postgres names, as format_type
# writes them): a name, a length or a precision and scale, a time zone clause, an array's brackets.
# Matched with runs of spaces already made one: a pattern that takes any number of them between
# its parts took seconds to refuse a long run of spaces before a character it doesn't allow.
_SHAPE = re.compile(
    r"([a-z]+(?: [a-z]+)*?) ?(?:\( ?([0-9]+) ?(?:, ?(-?[0-9]+) ?)?\))? ?(?:(with|without) time zone)?",
    re.ASCII,
)
_SPACES = re.compile(" +")
# Longer than any built-in type's name with its precision.
MAX_TYPE_LENGTH = 100

INTEGERS = ("smallint", "integer", "bigint")


@dataclass(frozen=True)
class SourceType:
    # A source column's type, read once from the name its SourceSchema gives. `name` is the type's
    # own words without what follows them ("character varying", "timestamp"), for an array its
    # elements'. Text that isn't in the shape of a built-in type (an enum, a domain, a type of
    # another schema) has no name, so it is never taken for the built-in type it begins like: an
    # enum named numeric_kind is not a numeric.
    text: str
    name: str
    params: tuple[int, ...] = ()
    zone: str | None = None
    array: bool = False

    @property
    def spelled(self) -> str:
        # The name with its time zone clause, as Postgres spells the type without its precision.
        return f"{self.name} {self.zone} time zone" if self.zone else self.name

    @property
    def element(self) -> "SourceType":
        return replace(self, text=self.text[:-2], array=False) if self.array else self

    @property
    def zoned(self) -> bool:
        return self.zone == "with"

    @property
    def json(self) -> bool:
        return self.named("json", "jsonb")

    @property
    def integer(self) -> bool:
        return self.named(*INTEGERS)

    @property
    def numeric(self) -> bool:
        return self.kind("numeric", "decimal")

    @property
    def decimal(self) -> tuple[int, int] | None:
        # A numeric's declared (precision, scale), the scale signed (Postgres allows numeric(5,-2)),
        # or None when it declares neither.
        if not self.params:
            return None
        return self.params[0], self.params[1] if len(self.params) > 1 else 0

    @property
    def timestamp(self) -> bool:
        return not self.array and self.name == "timestamp"

    @property
    def time(self) -> bool:
        return not self.array and self.name == "time"

    @property
    def fraction(self) -> int | None:
        # The fractional-second digits a time or timestamp declares (6 when it names none, as
        # Postgres's default), or None for any other type.
        if not (self.timestamp or self.time) or len(self.params) > 1:
            return None
        return self.params[0] if self.params else 6

    @property
    def length(self) -> int | None:
        return self.params[0] if self.params else None

    def kind(self, *names: str) -> bool:
        # One of these types, whatever length or precision it declares.
        return not self.array and self.zone is None and self.name in names

    def named(self, *names: str) -> bool:
        # One of these types exactly, for a type that declares nothing more.
        return self.kind(*names) and not self.params


@lru_cache(maxsize=4096)
def parse(type_str: str) -> SourceType:
    text = _SPACES.sub(" ", type_str).strip(" ").lower()
    array = text.endswith("[]")
    inner = text[:-2].rstrip(" ") if array else text
    m = _SHAPE.fullmatch(inner) if len(type_str) <= MAX_TYPE_LENGTH else None
    if m is None:
        return SourceType(text=text, name="", array=array)
    params = tuple(int(p) for p in m.group(2, 3) if p is not None)
    return SourceType(text=text, name=m.group(1), params=params, zone=m.group(4), array=array)
