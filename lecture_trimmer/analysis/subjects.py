"""Subject and class-type briefs added to the editor instructions.

Detection is deterministic keyword scoring over the user's subject hint and the
transcript, so the same lecture always receives the same brief. A pack only adds
contrast examples; the core editorial brief is identical for every subject.
"""
import re

PACKS = {
    "physics": (
        "Physics. Questions are numericals and MCQs: a teacher states givens ('a ball is thrown at 20 m/s'),"
        " asks to find something, often runs a chat poll, then solves and reveals the answer. Deriving a"
        " general relation with symbols (v = u + at, t = u/g) is concept, even with a ball or car as the"
        " setting. Silent board work inside a solution belongs to that task. 'Short trick' segments and"
        " sign-convention explanations are academic.",
        ("velocity", "acceleration", "force", "momentum", "gravity", "projectile", "displacement",
         "newton", "energy", "current", "voltage", "resistance", "electric", "magnetic", "wave",
         "optics", "lens", "friction", "torque", "kinematics", "physics", "joule", "m/s")),
    "chemistry": (
        "Chemistry. Mnemonics, rhymes and songs that encode facts (periodic table orders, reactivity series)"
        " are academic, not off-topic. Reaction mechanisms, named reactions, colours, smells and exceptions are"
        " exam facts. Questions are 'predict the product', 'which is more acidic', MCQs and assertion-reason."
        " Explaining a mechanism with a sample molecule is illustration unless students are asked to answer.",
        ("reaction", "mole", "bond", "electron", "orbital", "acid", "base", "salt", "oxidation",
         "reduction", "organic", "alkane", "alkene", "benzene", "periodic", "valency", "molarity",
         "compound", "element", "chemistry", "hybridisation", "hybridization", "isomer")),
    "mathematics": (
        "Mathematics. Long silences usually mean board work and belong to the surrounding activity."
        " A second method or a shortcut for the same problem is academic. Proving a general theorem is"
        " concept; 'prove that ... for the given triangle' or 'find x' posed to students is a task."
        " Multiple solved examples in a row are separate tasks when each has its own question.",
        ("equation", "integral", "derivative", "differentiation", "integration", "matrix", "triangle",
         "theorem", "polynomial", "quadratic", "probability", "trigonometry", "sin", "cos", "tan",
         "limit", "function", "graph", "algebra", "geometry", "maths", "mathematics", "vector")),
    "biology": (
        "Biology. Reading NCERT lines and explaining them is core concept, even when slow or repetitive."
        " Diagram drawing with labelling is academic. Real-life cases used to explain (a coma patient,"
        " a disease) are illustrations. Questions are mostly MCQs, PYQs, assertion-reason and"
        " match-the-column; theory usually dominates a biology class. Motivation that mentions 'life' is"
        " still off-topic.",
        ("cell", "organism", "tissue", "species", "photosynthesis", "respiration", "enzyme", "dna",
         "gene", "chromosome", "reproduction", "plant", "animal", "kingdom", "ncert", "biology",
         "metabolism", "hormone", "organ", "protein", "taxonomy", "evolution", "ecosystem")),
    "social_science": (
        "History, civics, geography or economics. Narratives and stories ARE the content: a story that"
        " explains a movement, a reform or a cause is concept, not off-topic. Dates, names, maps and"
        " causes are exam facts. Current-affairs chat with no syllabus link is off-topic. Questions are"
        " source-based questions, answer-writing practice and MCQs.",
        ("history", "colonial", "movement", "revolution", "empire", "constitution", "parliament",
         "democracy", "geography", "economics", "civics", "british", "mughal", "independence",
         "climate", "resources", "census", "gdp")),
    "english": (
        "English or literature. Reciting or reading a poem, song or passage that is being analysed is"
        " academic. Grammar rules with example sentences are concept with illustrations. Questions are"
        " comprehension, grammar exercises and answer-writing. Life advice inspired by the text is"
        " off-topic unless it explains the text's theme.",
        ("poem", "poet", "chapter", "grammar", "tense", "noun", "verb", "adjective", "passage",
         "comprehension", "literature", "stanza", "metaphor", "author", "essay")),
    "computer_science": (
        "Computer science. Silent typing and running code are academic demonstrations. Debugging a"
        " compile or runtime error is teaching, not a technical issue; only real software, screen-share"
        " or connection trouble is technical. Questions are coding problems and output-prediction MCQs.",
        ("code", "program", "function", "loop", "array", "variable", "python", "java", "compile",
         "algorithm", "output", "syntax", "string", "class", "object", "recursion", "database")),
    "commerce": (
        "Commerce, accountancy, business studies or economics numericals. 'Pass the journal entry',"
        " 'prepare the ledger/trial balance', 'calculate depreciation/ratio' posed to students are tasks;"
        " golden rules, formats and definitions are concept. Long silences are table or ledger writing"
        " and belong to the surrounding activity. Case studies used to explain are illustrations.",
        ("journal", "ledger", "debit", "credit", "balance sheet", "depreciation", "accountancy",
         "accounts", "trial balance", "partnership", "goodwill", "shares", "debentures", "cash flow",
         "ratio analysis", "business studies", "marketing", "management", "demand", "supply", "elasticity")),
    "language": (
        "Language class (Hindi, Sanskrit, English speaking, French and others). Drills ARE the lesson:"
        " 'repeat after me', recitation, chanting a conjugation or vocabulary list, and role-play"
        " dialogues are concept, never repetition or waiting. Grammar rules with example sentences are"
        " concept with illustrations. Questions are translation, fill-in-the-blank and sentence-making"
        " exercises posed to students.",
        ("vocabulary", "pronunciation", "conjugation", "sandhi", "samas", "shabd", "vakya", "repeat after me",
         "spoken english", "sanskrit", "shlok", "dhatu", "vyakaran", "vilom", "paryayvachi", "muhavare")),
    "current_affairs": (
        "Current affairs, general studies or UPSC/state-exam preparation. News discussion IS the"
        " syllabus: an event, scheme, judgement, report or appointment and its background are concept."
        " Linking it to a static topic is concept. Only talk with no exam link (sports banter, personal"
        " views unrelated to the item) is off_topic. Questions are MCQs and answer-writing practice.",
        ("current affairs", "upsc", "gs paper", "prelims", "mains", "scheme", "ministry", "supreme court",
         "judgement", "summit", "report released", "index", "appointed", "bilateral", "editorial", "pib",
         "yojana", "amendment", "bill passed", "ordinance")),
    "aptitude": (
        "Aptitude, quantitative ability, reasoning or data interpretation (SSC, banking, CAT, placement)."
        " Many short questions follow one another; each question with its own statement is its own task."
        " A shortcut or trick explained once and reused is concept and a dependency of the later tasks."
        " A data set or passage followed by several questions is one task. Silent calculation is board work.",
        ("percentage", "profit and loss", "time and work", "speed distance", "ratio", "average",
         "simple interest", "compound interest", "mixture", "alligation", "syllogism", "coding decoding",
         "blood relation", "seating arrangement", "data interpretation", "quant", "aptitude", "reasoning",
         "shortcut", "trick")),
}

CLASS_TYPES = {
    "revision": ("One-shot or revision class: very dense; tighten very little and keep every fact.",
                 ("one shot", "oneshot", "revision", "marathon", "crash course")),
    "doubt": ("Doubt class: almost every student doubt with its answer is study (task_doubt or concept_doubt).",
              ("doubt class", "doubt session", "doubt clearing")),
    "test_discussion": ("Test or paper discussion: each discussed question is a task; score talk and ranks are logistics.",
                        ("test discussion", "paper discussion", "pyq", "previous year", "solution discussion")),
    "speed_practice": ("Speed practice: many short questions in a row, each its own task; the attempt window "
                       "after each is attempt_wait; a trick shared across questions is concept.",
                       ("speed practice", "rapid fire", "quick practice", "mock", "sprint", "practice session",
                        "question practice", "dpp discussion")),
}


def _score(text, words):
    return sum(len(re.findall(r"\b" + re.escape(word) + r"\b", text)) for word in words)


def detect_subject(context, units):
    """Return (subject key or None, class-type key or None)."""
    hint = (context or "").lower()
    for key in PACKS:
        if key.replace("_", " ") in hint or (key == "mathematics" and re.search(r"\bmaths?\b", hint)):
            return key, _class_type(hint)
        if key == "commerce" and re.search(r"\b(accountancy|accounts|business studies)\b", hint):
            return key, _class_type(hint)
    for key, (_, words) in PACKS.items():
        if _score(hint, words):
            return key, _class_type(hint)
    sample = " ".join(u.text for u in units[:400]).lower()
    scores = {key: _score(sample, words) for key, (_, words) in PACKS.items()}
    best = max(scores, key=scores.get)
    ranked = sorted(scores.values(), reverse=True)
    # Ambiguous or keyword-poor transcripts get only the universal brief.
    if ranked[0] < 8 or ranked[0] < 1.5 * ranked[1]:
        return None, _class_type(hint)
    return best, _class_type(hint)


def _class_type(hint):
    for key, (_, words) in CLASS_TYPES.items():
        if any(word in hint for word in words):
            return key
    return None


def subject_brief(context, units):
    subject, class_type = detect_subject(context, units)
    lines = []
    if subject:
        lines.append("Subject notes: " + PACKS[subject][0])
    if class_type:
        lines.append("Class type: " + CLASS_TYPES[class_type][0])
    return subject, class_type, "\n".join(lines)
