"""Subjects a session or a post can be about: how to name them, their hashtag, and lines that are always true.

The founder's report is never quoted in a post, because it can hold a child's name, a school or an unconfirmed number.
Only the subjects below are picked out of it.
"""
from __future__ import annotations

import re
from dataclasses import dataclass


@dataclass(frozen=True)
class Topic:
    pattern: str
    name: str                       # completes "our session on ..."
    tag: str
    lines: tuple[str, ...]          # true whatever happened in the session


TOPICS = (
    Topic(r"wind ?tunnels?", "wind tunnel testing", "#Aerodynamics", (
        "Air is invisible until you give it something to push against. Then every curve starts to matter.",
        "A wind tunnel settles arguments: you change one thing, test again, and the numbers answer.")),
    Topic(r"rockets?|rocketry", "rockets", "#Rocketry", (
        "A rocket is a lesson in balance: too heavy and it stays, too light and it wanders.",
        "Fins, weight, angle: change one and the whole flight changes with it.")),
    Topic(r"drones?|quadcopters?", "drones", "#Drones", (
        "A drone stays up by correcting itself hundreds of times a second. Working out how is half the fun.",
        "Four motors, one balance problem. That is where flight control begins.")),
    Topic(r"robots?|robotics", "robotics", "#Robotics", (
        "A robot does exactly what you told it to do, which is how you find out what you forgot to say.",
        "Sense, decide, move. Every robot, small or large, comes down to those three steps.")),
    Topic(r"micro ?controllers?|sensors?", "electronics with sensors", "#Electronics", (
        "A sensor and a few lines of code turn a question about the world into something you can measure.",
        "The first blinking light looks small. It means the circuit, the code and the idea all agree.")),
    Topic(r"circuits?|electronics|leds|led (?:lights?|strips?)|solder(?:ing)?", "electronics", "#Electronics", (
        "When a circuit does not work, you trace it wire by wire. That patience is the real skill.",
        "A circuit is a promise that everything is connected. One loose wire is enough to break it.")),
    Topic(r"coding|programming|(?<!from )scratch|python|app building", "coding", "#Coding", (
        "Code rarely works the first time. Finding out why is where the learning is.",
        "Good code starts on paper: say the steps out loud, then teach them to the machine.")),
    Topic(r"3d[ -]?print(?:ing|ed|er|ers)?", "3D printing", "#3DPrinting", (
        "Draw it, print it, hold it, and see at once what you would change.",
        "A printed part is a sketch you can drop on the floor and learn from.")),
    Topic(r"cad|design thinking|prototyp\w+", "design and prototyping", "#DesignThinking", (
        "The first version is for learning. The second version is for showing.",
        "A prototype is a question in physical form: does this work, and for whom?")),
    Topic(r"(?:balsa|model|toy) ?cars?|cars? (?:design\w*|test\w*)|aerodynamics?",
          "model cars", "#Engineering", (
        "Weight, wheels, shape: a small car asks the same questions as a big one.",
        "Every gram and every curve is a choice, and one test run shows you which ones were right.")),
    Topic(r"bridges?|towers?|structures?", "building structures", "#Engineering", (
        "Load a structure until it gives way and you learn exactly where it needed help.",
        "Triangles hold where squares fold. You only have to build one of each to remember it.")),
    Topic(r"hydroponics?|farming|plants|gardening", "growing food with less water", "#Hydroponics", (
        "Plants do not need soil so much as what soil gives them. That idea opens up a lot of places to grow.",
        "Growing food is engineering too: water, light, food and time, in the right amounts.")),
    Topic(r"solar|renewables?|wind energy|batter(?:y|ies)", "clean energy", "#CleanEnergy", (
        "Turn a panel a few degrees and watch the reading change. Energy stops being an abstract word.",
        "Clean energy is a set of practical problems, and practical problems like curious people.")),
    Topic(r"artificial intelligence|machine learning|\bai\b", "how AI works", "#AIForAll", (
        "The best way to stop being impressed by a machine is to learn how it makes its guess.",
        "Asking where the answer came from is the most useful skill anyone can bring to AI.")),
    Topic(r"math|maths|mathematics|geometry", "maths you can use", "#Maths", (
        "Maths makes more sense once something in your hands depends on the answer.",
        "Measure, estimate, check. Numbers behave differently when you need them.")),
    Topic(r"science (?:fair|experiments?)|experiments?|chemistry|physics|biology", "science experiments", "#Science", (
        "Guess first, then test. Being wrong is only the first half of an experiment.",
        "An experiment is a fair question, asked so that the answer cannot flatter you.")),
)
NEGATED = re.compile(r"\b(?:no|not|never|without|cancel\w*|postpone\w*|skipp?ed|couldn'?t|didn'?t|wasn'?t|nahi+|"
                     r"next time|next week|agli baar)\b", re.I)


def topic_in(text: str, *, happened: bool = False) -> Topic | None:
    """The first subject named. With `happened`, a part of the text saying something did not take place is left out."""
    parts = re.split(r"[.;,\n]|\bbut\b|\blekin\b", text or "")
    if happened:
        parts = [p for p in parts if not NEGATED.search(p)]
    said = " . ".join(parts)
    found = [(m.start(), i, t) for i, t in enumerate(TOPICS)
             if (m := re.search(rf"\b(?:{t.pattern})\b", said, re.I))]
    return min(found)[2] if found else None
