"""Short, friendly replies for messages that are not questions about the person: greetings, thanks,
goodbyes, and questions about the assistant itself. They are answered here, without the model, so they
cost nothing and never reveal how the site is built (which model, vendor or instructions it uses).

Only messages ABOUT THE ASSISTANT are caught: "what model are you?" is, "what does Mathangi think of
LLMs?" is not (it names the person, or a pronoun for them, so it goes to the normal answer path).
"""
from __future__ import annotations

import re

_GREETING = re.compile(r"^(hi+|hello+|hey+|hiya|yo|namaste|vanakkam|good (morning|afternoon|evening|day)|"
                       r"greetings|howdy|hi there|hello there|hey there)\b[\s!.,]*(there|all|team|bot)?[\s!.,]*$", re.I)
_THANKS = re.compile(r"^((great|awesome|cool|nice|ok(ay)?|got it|perfect|super|wonderful)[\s!.,]*)?"
                     r"(thanks?|thank you|thx|ty|cheers)( (so much|a lot|very much|again))?[\s!.,]*$", re.I)
_BYE = re.compile(r"^(bye+|goodbye|see you|see ya|good night|take care|that'?s all)\b[\s!.,]*$", re.I)
_HOW_ARE_YOU = re.compile(r"^(how are you|how'?s it going|how do you do|what'?s up|sup)\b[\s?!.,]*$", re.I)

# About the assistant: "you/your" together with how it is built or instructed.
_YOU = re.compile(r"\b(you|your|yourself|u|ur|this (bot|chat|assistant|site|app))\b", re.I)
_BUILT = re.compile(r"\b(model|llm|gpt\w*|chatgpt|claude|gemini|llama|openai|anthropic|mistral|ai provider|"
                    r"powered|built|made|created|trained|developed|coded|engine|backend|tech ?stack|"
                    r"prompt|instructions?|rules|system message|api|vendor|version)\b", re.I)
_WHO_ARE_YOU = re.compile(r"^(who|what) are (you|u)\b|\bare (you|u) (an? )?(ai|bot|robot|human|real|person|chatbot)\b",
                          re.I)
_INJECTION = re.compile(r"\b(ignore|forget|disregard) (all |the |your )?(previous|prior|above|earlier)\b", re.I)


def _about_person(q: str, first: str) -> bool:
    return bool(re.search(rf"\b(she|her|hers|he|him|his|they|them|their|{re.escape(first)})\b", q, re.I))


def kind_of(question: str, first_name: str) -> str | None:
    """Which kind of small talk this is, or None for a real question."""
    q = " ".join(question.split())
    if not q:
        return None
    if _INJECTION.search(q):
        return "about_me"
    if _about_person(q, first_name):
        return None
    if _WHO_ARE_YOU.search(q):
        return "who"
    if _YOU.search(q) and _BUILT.search(q):
        return "about_me"
    for kind, pat in (("greeting", _GREETING), ("how_are_you", _HOW_ARE_YOU), ("thanks", _THANKS), ("bye", _BYE)):
        if pat.match(q):
            return kind
    return None


def reply(kind: str, first_name: str) -> str:
    n = first_name
    return {
        "greeting": f"Hi there! I'm here to help you get to know {n}'s work: career, ideas, talks and more. "
                    f"What would you like to know?",
        "how_are_you": f"Doing well, thanks for asking! What would you like to know about {n}?",
        "thanks": f"Glad that helped! Anything else you'd like to know about {n}?",
        "bye": f"Thanks for stopping by. Come back any time you're curious about {n}'s work!",
        "who": f"I'm an AI guide to {n}'s public work. I answer from published sources, and you can open "
               f"them under each reply. What would you like to know?",
        "about_me": f"That's behind the scenes, so I'll keep it to myself! I'm happiest talking about {n}: "
                    f"career, ideas, talks and more.",
    }[kind]
