"""Mini movies for the 3.5" screen: short, true, illustrated stories of perseverance and discipline.

Each story is 5-7 scenes. A scene = an animated illustration (see scenes/cinema.py ART) + one short
caption revealed like a typewriter. Text placeholders filled at play time:
{weeks_lived}, {weeks_total}, {weeks_left}, {days_left_year}.
Facts are kept to what is well documented; legends are marked as such ("an old story says...").
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Optional, Tuple


@dataclass(frozen=True)
class Scene:
    art: str
    text: str
    param: Optional[str] = None  # art-specific (e.g. chalkboard formula, terminal lines)


@dataclass(frozen=True)
class Story:
    id: str
    title: str
    kicker: str
    scenes: Tuple[Scene, ...]


STORIES: Tuple[Story, ...] = (
    Story("epictetus", "The Slave Who Was Free", "HIERAPOLIS · 1ST CENTURY", (
        Scene("chains", "A boy named Epictetus is born a slave in Hierapolis, about two thousand years ago."),
        Scene("chains", "An old story says his master twisted his leg. 'You will break it,' he said, calm. It broke. 'Did I not tell you?'"),
        Scene("scroll", "Freed later in life, he became a teacher. He owned almost nothing, and he walked with a limp."),
        Scene("stars", "He taught one idea his whole life: some things are within our power, and some are not."),
        Scene("candle", "Your judgments, your choices, your effort: yours. Everything else: not yours."),
        Scene("sunrise", "So work only on what is yours. Today, that is enough."),
    )),
    Story("marcus", "Notes To Himself", "DANUBE FRONTIER · 170s AD", (
        Scene("tent", "The most powerful man on Earth is camped in the cold, at war on the Danube frontier."),
        Scene("candle", "At night, by lamplight, Emperor Marcus Aurelius writes notes in Greek. Not to anyone. To himself."),
        Scene("scroll", "Be patient. Be just. Do the work in front of you. Don't waste time on what others think."),
        Scene("hourglass", "Plague and war surrounded him for years. He kept writing, and kept going."),
        Scene("book", "We call those private notes the Meditations. People have read them for almost two thousand years."),
        Scene("sunrise", "Lesson: govern yourself first. The rest follows."),
    )),
    Story("stockdale", "Seven And A Half Years", "NORTH VIETNAM · 1965", (
        Scene("parachute", "September 1965. U.S. Navy pilot James Stockdale is shot down over North Vietnam."),
        Scene("parachute", "Falling, he tells himself he is leaving the world of technology and entering the world of Epictetus."),
        Scene("prison", "He is held for more than seven years. Years of solitary confinement, torture, and leg irons."),
        Scene("prison", "He keeps the prisoners together, tapping messages through the walls in code."),
        Scene("candle", "Later he said the ones who broke were the optimists: 'out by Christmas', then the next Christmas..."),
        Scene("sunrise", "Face the brutal facts. Never lose faith that you will prevail. He came home in 1973."),
    )),
    Story("drop", "The Drop And The Stone", "ON CONSISTENCY", (
        Scene("drop", "A drop of water is weaker than a stone. Much weaker.", "0.15"),
        Scene("drop", "But it falls again. And again. And again.", "0.4"),
        Scene("drop", "Ovid wrote it two thousand years ago: gutta cavat lapidem. Dripping water hollows out stone.", "0.7"),
        Scene("hourglass", "Not by force. By returning, every single day."),
        Scene("stars", "The Prophet (pbuh) said: the most beloved deeds to Allah are the most consistent, even if small."),
        Scene("sunrise", "Every day alike. Every year different."),
    )),
    Story("khabib", "The Boy From Sildi", "DAGESTAN", (
        Scene("village", "Sildi, a small mountain village in Dagestan. A father, Abdulmanap, trains his son to wrestle."),
        Scene("bear", "As a boy, Khabib even wrestles a young bear. The video still exists."),
        Scene("hourglass", "Then years of the same simple routine: train, pray, eat, sleep. Repeat."),
        Scene("laurel", "He goes 29 wins, 0 losses, and becomes UFC lightweight champion.", "29-0"),
        Scene("candle", "In 2020 his father dies. Months later Khabib wins again, then retires, keeping a promise to his mother."),
        Scene("sunrise", "'If I give my word, I have to follow this.'"),
    )),
    Story("khwarizmi", "The Man Behind 'Algorithm'", "BAGHDAD · ~820 AD", (
        Scene("stars", "Baghdad, around 820. The House of Wisdom gathers the knowledge of the world."),
        Scene("scroll", "A scholar, Muhammad ibn Musa al-Khwarizmi, writes a book on solving equations."),
        Scene("board", "From its title, al-jabr, we get the word 'algebra'.", "x² + 10x = 39"),
        Scene("terminal", "From his name, written in Latin as 'Algoritmi', we get the word 'algorithm'.", "def solve(a, b, c):|    ...|# al-Khwarizmi, 820"),
        Scene("terminal", "Every program you will ever write carries his name.", "$ python main.py|ok"),
        Scene("sunrise", "Build things that outlive you."),
    )),
    Story("haytham", "Light In A Dark Room", "CAIRO · ~1011", (
        Scene("stars", "Cairo. A scholar, Ibn al-Haytham, claims he can control the floods of the Nile."),
        Scene("sunrise", "He travels south, studies the river, and realizes it is impossible."),
        Scene("prison", "Fearing the caliph, he is said to have feigned madness, and he lived confined for years."),
        Scene("lens", "In the dark he studies light: how it enters a small hole and paints the world upside down."),
        Scene("book", "His Book of Optics insists on one thing: test every idea by experiment."),
        Scene("candle", "Confinement did not stop him. It focused him."),
    )),
    Story("biruni", "Measuring The Earth From A Hill", "NANDANA · 11TH CENTURY", (
        Scene("village", "Around the 1020s, the scholar al-Biruni climbs a hill near Nandana, in today's Pakistan."),
        Scene("earth", "He measures the hill's height, then the small angle at which the horizon dips below him."),
        Scene("board", "With nothing but that angle and trigonometry, he computes the radius of the Earth.", "R = h·cos(a) / (1 - cos(a))"),
        Scene("earth", "His answer is within about one percent of the modern value."),
        Scene("sunrise", "One mind. One hill. The whole planet."),
    )),
    Story("ramanujan", "The Clerk Who Wrote To Cambridge", "MADRAS · 1913", (
        Scene("candle", "Madras, 1913. A poor clerk with little formal training fills notebooks with formulas."),
        Scene("letter", "He writes to the mathematician G. H. Hardy in Cambridge, with pages of results."),
        Scene("board", "Hardy said some must be true, because no one would have the imagination to invent them.", "1 + 2 + 3 + ... "),
        Scene("board", "Visiting him once, Hardy called his taxi's number dull. 'No,' said Ramanujan, 'it is very interesting.'", "1729"),
        Scene("board", "The smallest number that is a sum of two cubes in two different ways.", "1729 = 1³+12³ = 9³+10³"),
        Scene("sunrise", "Talent is a seed. Obsession, every day, is the water."),
    )),
    Story("stoll", "Seventy-Five Cents", "BERKELEY · 1986", (
        Scene("terminal", "Berkeley, 1986. An astronomer turned sysadmin, Clifford Stoll, finds a 75-cent accounting error.", "acct: 0.75 USD missing"),
        Scene("terminal", "Most people would ignore 75 cents. He follows it.", "$ last | grep hunter"),
        Scene("terminal", "It leads to an intruder breaking into military computers across the network.", "login: guest|ACCESS GRANTED"),
        Scene("stars", "For months he watches, logs, and traces the intruder, night after night."),
        Scene("terminal", "The trail ends in Germany: a hacker selling what he found to the KGB.", "trace: hannover.de|case: KGB"),
        Scene("sunrise", "In security, small anomalies are big stories. Notice everything."),
    )),
    Story("faraday", "The Bookbinder's Apprentice", "LONDON · 1805", (
        Scene("book", "London, 1805. A poor boy of fourteen, Michael Faraday, is apprenticed to a bookbinder."),
        Scene("candle", "He reads the books he binds, especially the ones about electricity and chemistry."),
        Scene("scroll", "He attends Humphry Davy's lectures, writes careful notes, binds them, and sends them to Davy."),
        Scene("coil", "Davy hires him. In 1831 Faraday discovers electromagnetic induction."),
        Scene("coil", "Every generator powering this little screen runs on his discovery."),
        Scene("sunrise", "Learn in public. Show your work."),
    )),
    Story("euler", "Blind, And Faster", "ST PETERSBURG · 1771", (
        Scene("board", "Leonhard Euler loses the sight of one eye in his thirties.", "e^(iπ) + 1 = 0"),
        Scene("eye", "By 1771 he is almost completely blind."),
        Scene("board", "He keeps working: doing the math in his head and dictating it to others.", "V - E + F = 2"),
        Scene("book", "Nearly half of his enormous body of work comes after he loses his sight."),
        Scene("sunrise", "A limit doesn't end the work. It changes how you do it."),
    )),
    Story("newton", "The Plague Years", "WOOLSTHORPE · 1665", (
        Scene("hourglass", "1665. Plague closes Cambridge. A young student, Isaac Newton, goes home to the countryside."),
        Scene("apple", "Alone, he thinks about light, motion, and why the Moon doesn't fall."),
        Scene("board", "In about two years he lays foundations for calculus, optics, and gravitation.", "F = G·m₁m₂ / r²"),
        Scene("sunrise", "Isolation can be a prison or a workshop. You choose which."),
    )),
    Story("wilma", "Braces Off", "TENNESSEE · 1940s", (
        Scene("village", "Tennessee, the 1940s. A young girl, Wilma Rudolph, gets polio. Her left leg weakens."),
        Scene("hourglass", "She wears a leg brace for years. Her family massages her leg, every day."),
        Scene("runner", "By about twelve she walks without it. Then she starts to run."),
        Scene("laurel", "Rome, 1960: three Olympic gold medals.", "3×GOLD"),
        Scene("sunrise", "The beginning doesn't decide the ending."),
    )),
    Story("turing", "The Machine On A Tape", "CAMBRIDGE · 1936", (
        Scene("board", "1936. Alan Turing, 24, imagines a simple machine reading and writing symbols on a tape.", "δ(q, a) → (q', b, R)"),
        Scene("terminal", "That idea, the Turing machine, defines what any computer can compute.", "0 1 1 0 [1] 0 1"),
        Scene("gears", "In the war, at Bletchley Park, he helps design the Bombe to break Enigma messages."),
        Scene("gears", "Historians believe the codebreakers shortened the war and saved many lives."),
        Scene("sunrise", "Your field was born from people solving impossible problems. Join them."),
    )),
    Story("memento", "Memento Mori", "REMEMBER", (
        Scene("hourglass", "In Rome, a triumphant general heard a voice behind him: 'Remember, you are mortal.'"),
        Scene("candle", "Not to make him sad. To make him wise."),
        Scene("stars", "If you live to eighty, you get about {weeks_total} weeks."),
        Scene("hourglass", "You have already lived {weeks_lived} of them."),
        Scene("stars", "This year has {days_left_year} days left."),
        Scene("sunrise", "So what will you do with this one?"),
    )),
)

STORY_BY_ID = {s.id: s for s in STORIES}
