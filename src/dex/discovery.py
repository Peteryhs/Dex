"""A small, offline catalog for intentional, single-destination web discoveries."""

from __future__ import annotations

import random
import re
from dataclasses import dataclass
from urllib.parse import urlsplit

from dex.storage.db import Database
from dex.types import Alternative, Plan, Step, StepKind

PICK_KEY = "@discovery"
_HISTORY = "discovery.recent"


@dataclass(frozen=True)
class Place:
    topic: str
    name: str
    url: str
    idea: str

    @property
    def host(self) -> str:
        return urlsplit(self.url).netloc.removeprefix("www.")


# Every card links directly to the activity. No remote feeds or user-provided URLs.
_PLACES = (
    Place(
        "space",
        "Eyes on the Solar System",
        "https://eyes.nasa.gov/apps/solar-system/",
        "Fly alongside a NASA spacecraft and fast-forward its orbit.",
    ),
    Place(
        "space",
        "Stellarium",
        "https://stellarium.com/sky/",
        "Find a planet in tonight’s sky and trace its constellation.",
    ),
    Place(
        "space",
        "Astronomy Picture of the Day",
        "https://science.nasa.gov/apod/",
        "See today’s view of the universe with an astronomer’s explanation.",
    ),
    Place(
        "space",
        "If the Moon Were Only 1 Pixel",
        "https://www.joshworth.com/dev/pixelspace/pixelspace_solarsystem.html",
        "Scroll from the Sun to Pluto at the scale of a single pixel.",
    ),
    Place(
        "space",
        "Eyes on Exoplanets",
        "https://eyes.nasa.gov/apps/exo/",
        "Visit a planet beyond our solar system and compare it with Earth.",
    ),
    Place(
        "tools",
        "Squoosh",
        "https://squoosh.app/",
        "Shrink an image and compare the quality with a split-screen slider.",
    ),
    Place(
        "tools",
        "Excalidraw",
        "https://excalidraw.com/",
        "Sketch a flowchart with a hand-drawn finish.",
    ),
    Place(
        "tools",
        "Desmos",
        "https://www.desmos.com/calculator",
        "Plot y = sin(a x) and add a slider to change the frequency.",
    ),
    Place(
        "tools",
        "Photopea",
        "https://www.photopea.com/",
        "Open a layered design or cut out a background in your browser.",
    ),
    Place(
        "tools",
        "diagrams.net",
        "https://app.diagrams.net/",
        "Map out a project with connected shapes and export it as an SVG.",
    ),
    Place(
        "design",
        "Adobe Color",
        "https://color.adobe.com/create/color-wheel",
        "Drag a color around the wheel to build a matching palette.",
    ),
    Place(
        "design",
        "Material Symbols",
        "https://fonts.google.com/icons",
        "Tune the weight of an icon and download it as an SVG.",
    ),
    Place(
        "design",
        "Color Contrast Checker",
        "https://webaim.org/resources/contrastchecker/",
        "Check whether a text and background color pair is readable.",
    ),
    Place(
        "design",
        "Type Scale",
        "https://typescale.com/",
        "Try a font pairing and tune the size ratio of your headings.",
    ),
    Place(
        "design",
        "Haikei",
        "https://app.haikei.app/",
        "Shape layered waves and export a custom SVG background.",
    ),
    Place(
        "code",
        "Flexbox Froggy",
        "https://flexboxfroggy.com/",
        "Guide frogs to their lily pads with a few lines of CSS.",
    ),
    Place(
        "code",
        "Grid Garden",
        "https://cssgridgarden.com/",
        "Water a carrot patch while learning CSS Grid.",
    ),
    Place(
        "code",
        "MDN Playground",
        "https://developer.mozilla.org/en-US/play",
        "Test a tiny HTML, CSS or JavaScript idea in a live sandbox.",
    ),
    Place(
        "code",
        "Cubic Bézier",
        "https://cubic-bezier.com/",
        "Draw a motion curve, preview it and copy its CSS.",
    ),
    Place(
        "code",
        "Algorithm Visualizations",
        "https://visualgo.net/en/sorting",
        "Watch two sorting algorithms race on the same data.",
    ),
    Place(
        "music",
        "Song Maker",
        "https://musiclab.chromeexperiments.com/Song-Maker/",
        "Paint a melody on a grid, then add a beat underneath.",
    ),
    Place(
        "music",
        "Learning Synths",
        "https://learningsynths.ableton.com/",
        "Turn a plain tone into a synth sound with interactive controls.",
    ),
    Place(
        "music",
        "BeepBox",
        "https://www.beepbox.co/",
        "Compose a looping chiptune and save it in a link.",
    ),
    Place(
        "music",
        "Learning Music",
        "https://learningmusic.ableton.com/",
        "Rebuild a drum pattern and hear how the groove changes.",
    ),
    Place(
        "music",
        "Spectrogram",
        "https://musiclab.chromeexperiments.com/Spectrogram/",
        "See which frequencies light up as different instruments play.",
    ),
    Place(
        "maps",
        "Earth Wind Map",
        "https://earth.nullschool.net/",
        "Spin the globe and follow the wind through a storm.",
    ),
    Place(
        "maps",
        "NASA Worldview",
        "https://worldview.earthdata.nasa.gov/",
        "Compare satellite views of the same place on two dates.",
    ),
    Place(
        "maps",
        "Latest Earthquakes",
        "https://earthquake.usgs.gov/earthquakes/map/",
        "Find the latest earthquakes and compare their depths.",
    ),
    Place(
        "maps",
        "OpenRailwayMap",
        "https://www.openrailwaymap.org/",
        "Trace a railway across borders and into its stations.",
    ),
    Place(
        "maps",
        "Historic Aerial Views",
        "https://livingatlas.arcgis.com/wayback/",
        "Use the timeline to see how a city has changed from above.",
    ),
    Place(
        "learn",
        "The Size of Space",
        "https://neal.fun/size-of-space/",
        "Zoom from an astronaut to the largest structures in the universe.",
    ),
    Place(
        "learn",
        "The Deep Sea",
        "https://neal.fun/deep-sea/",
        "Descend through ocean habitats to the bottom of the Mariana Trench.",
    ),
    Place(
        "learn",
        "Seeing Theory",
        "https://seeing-theory.brown.edu/basic-probability/index.html",
        "Run visual experiments to see how probability works.",
    ),
    Place(
        "learn",
        "Build an Atom",
        "https://phet.colorado.edu/sims/html/build-an-atom/latest/build-an-atom_all.html",
        "Assemble particles and see which element you’ve built.",
    ),
    Place(
        "learn",
        "The Evolution of Trust",
        "https://ncase.me/trust/",
        "Explore how cooperation emerges in a short interactive story.",
    ),
)
PLACES = {place.url: place for place in _PLACES}
TOPICS = tuple(dict.fromkeys(place.topic for place in _PLACES))
_ALIASES = {
    "coding": "code",
    "programming": "code",
    "developer": "code",
    "dev": "code",
    "art": "design",
    "creative": "design",
    "astronomy": "space",
    "science": "learn",
    "learning": "learn",
    "geography": "maps",
    "map": "maps",
    "tool": "tools",
    "useful": "tools",
    "productivity": "tools",
    "website": "all",
    "site": "all",
    "again": "all",
    "anything": "all",
    "something": "all",
}
_TRIGGER = re.compile(
    r"(?:surprise me|i(?:'m|m| am) feeling lucky|feeling lucky|lucky)"
    r"(?:[ ,:]+(?:(?:with|about|for) )?(?:a |an |some |something )?(.+))?"
)


def topic_for(text: str) -> str | None:
    """Match a whole normalized command. Keep searches and dictation literal."""
    match = _TRIGGER.fullmatch(text.casefold().replace("’", "'"))
    if not match:
        return None
    raw = (match[1] or "all").removeprefix("about ")
    raw = re.sub(r" (?:website|site|tool|tools)$", "", raw)
    topic = _ALIASES.get(raw, raw)
    if topic not in (*TOPICS, "all") and text.casefold().startswith("lucky "):
        return None  # e.g. an ordinary search for Lucky Charms
    return topic


def spoken_discovery(text: str) -> bool:
    """Require a deliberate phrase for hands-free use, even for a valid topic."""
    return not text.casefold().startswith("lucky") and topic_for(text.rstrip(".!?, ")) in (
        *TOPICS,
        "all",
    )


def _recent(db: Database) -> list[str]:
    return [url for url in (db.get_meta(_HISTORY) or "").splitlines() if url in PLACES]


def remember(db: Database, url: str) -> None:
    """Only successful visits count. Bound local history to the size of the catalog."""
    newest = [url, *(prior for prior in _recent(db) if prior != url)]
    db.set_meta(_HISTORY, "\n".join(newest))


def plan_discovery(plan: Plan, topic: str, db: Database, pick: str | None, preview: bool) -> None:
    options = [p for p in _PLACES if topic in ("all", p.topic)]
    if not options:
        plan.errors.append("Try “surprise me” with " + ", ".join(TOPICS) + ".")
        return
    # Unopened destinations first, then least recently opened. A preview never
    # changes the order of future visits or makes a request to the destination.
    if pick is None:
        recent = {url: i for i, url in enumerate(_recent(db))}
        random.shuffle(options)
        options.sort(key=lambda p: recent.get(p.url, len(recent)), reverse=True)
        place = options[0]
    else:
        chosen = next((p for p in options if f"url:{p.url}" == pick), None)
        if chosen is None:
            plan.errors.append("That suggestion is unavailable. Shuffle to pick another.")
            return
        place = chosen
    step = Step(StepKind.URL_OPEN, url=place.url, name=place.name, action="discover", query=topic)
    if preview:
        step.alt_key = PICK_KEY
        step.alternatives = [
            Alternative("url", p.url, p.name, p.host, chosen=p == place) for p in options
        ]
    plan.steps.append(step)
    plan.trace.append({"rule": "discovery", "topic": topic, "url": place.url})
