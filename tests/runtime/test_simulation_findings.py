"""Runtime fixes for failure modes the Part 05 live simulations found (docs/EVAL_REPORT.md)."""

import json
from types import SimpleNamespace

import pytest
from sqlalchemy.orm import Session, sessionmaker

from baton.knowledge.grounding import ABSTAIN_REPLY, HEDGE_NOTE
from baton.runtime.agent import ESCALATION_REPLY, Agent
from baton.runtime.guardrails import wants_human
from baton.runtime.language import detect_language, localize
from baton.runtime.state import ConversationState
from tests.runtime.support import (
    ScriptedLLM,
    advance,
    call,
    decisions,
    say,
    state_of,
    traces_of,
)


@pytest.mark.parametrize(
    ("text", "language"),
    [
        ("Hola, quiero devolver las tazas de mi pedido NW-10002, por favor", "es"),
        ("Bonjour, je voudrais le suivi de ma commande NW-10008", "fr"),
        ("Where is my order NW-10002? I want to return it", "en"),
        ("return my blanket, la la land", "en"),  # two stray Spanish words aren't enough
        ("ok", "en"),
    ],
)
def test_detect_language(text: str, language: str) -> None:
    assert detect_language(text) == language


def test_runtime_sentences_are_translated_and_model_text_is_left_alone() -> None:
    text = f"Su devolución está creada.\n\n{HEDGE_NOTE}"
    spanish = localize(text, "es")
    assert spanish.startswith("Su devolución está creada.")
    assert HEDGE_NOTE not in spanish
    assert "centro de ayuda" in spanish
    assert localize(ESCALATION_REPLY, "fr").startswith("Merci de votre patience")
    assert localize(ABSTAIN_REPLY, "en") == ABSTAIN_REPLY


def test_a_spanish_conversation_gets_the_escalation_reply_in_spanish(agent: Agent) -> None:
    cid = agent.start_conversation("web")
    reply = agent.handle_turn(
        cid, "Hola, quiero devolver las tazas de mi pedido. Quiero hablar con una persona"
    )
    assert reply.status == "escalated"
    assert reply.text.startswith("Gracias por su paciencia")


@pytest.mark.parametrize(
    "text",
    [
        "fine. pass me to a teammate",
        "get me the teammate",
        "put me through to a person",
        "can I speak with a teammate",
        "connect me with an agent",
        "quiero hablar con una persona",
        "je veux parler à quelqu'un",
    ],
)
def test_more_ways_of_asking_for_a_person(text: str) -> None:
    assert wants_human(text)


@pytest.mark.parametrize(
    "text", ["I spoke to your teammate yesterday", "my teammate ordered it", "pass me the link"]
)
def test_mentions_of_people_are_not_requests(text: str) -> None:
    assert not wants_human(text)


def test_the_state_says_how_many_verification_attempts_are_left() -> None:
    state = ConversationState(conversation_id="c", channel="web", failed_verifications=["a", "b"])
    assert "Failed verification attempts: 2 of 3 (1 left before a teammate takes over)" in (
        state.summary(3)
    )
    assert "Failed verification attempts: 2\n" in state.summary() + "\n"


def _tool_results(llm: ScriptedLLM) -> list[dict[str, object]]:
    out = []
    for _, messages, _ in llm.agent_calls:
        for m in messages:
            if isinstance(m.content, list):
                out.extend(
                    json.loads(b.content)
                    for b in m.content
                    if getattr(b, "type", "") == "tool_result"
                )
    return out


def test_resolve_repeats_the_last_steps_instructions(
    agent: Agent, llm: ScriptedLLM, sessions: sessionmaker[Session]
) -> None:
    """Found by simulation: after RESOLVE the step left the system prompt, so the reply dropped
    what the step said to tell the customer ("tracking is emailed when it ships")."""
    cid = agent.start_conversation("web")
    llm.route_to = "where_is_my_order"
    ava = {"customer_id": "cus_0001", "order_number": "NW-10003", "zip": "98101"}
    llm.push(
        call(("verify_customer", ava)),
        call(advance(2), ("get_order", {"order_number": "NW-10003"})),
        call(advance(3)),
        call(advance("RESOLVE")),
        say("NW-10003 hasn't shipped yet; we'll email tracking when it does."),
    )
    agent.handle_turn(cid, "where is NW-10003? ava.thompson@example.com 98101")
    resolved = next(
        r for r in _tool_results(llm) if "Procedure resolved" in str(r.get("message", ""))
    )
    assert "Step 3 said: If the order is still processing" in str(resolved["message"])
    assert "tracking is emailed" in str(resolved["message"])


def test_grounding_evidence_includes_the_procedures_steps(agent: Agent) -> None:
    """Found by simulation: "the label is emailed" (return_item step 5) was trimmed as
    unsupported because only the policies were evidence."""
    aop = agent.bundle.get("return_item")

    turn = SimpleNamespace(
        kb_results=[],
        previous_kb_evidence=[],
        account_evidence=[],
        state=ConversationState(conversation_id="c", channel="web"),
        procedures={"return_item": aop},
    )
    evidence = agent._evidence(turn)  # type: ignore[arg-type]
    procedure = next(e for e in evidence if e.source == "procedure")
    assert "prepaid return label and packing instructions" in procedure.text
    assert "Returns are accepted within 30 days of delivery." in procedure.text


@pytest.mark.parametrize(
    ("text", "closing"),
    [
        ("great, thanks, that's all", True),
        ("That's all I needed.", True),
        ("Muchas gracias, eso es todo", True),
        ("merci, au revoir", True),
        ("one more q", False),
        ("thanks! where is my other order?", False),
        ("I want to cancel my tyre order", False),  # "ty" inside a word doesn't count
        ("thanks, my zip is 98101", False),  # data for the agent, not a goodbye
        ("thank you! it's ava.thompson@example.com", False),
        ("thanks, that's all for NW-10004", False),
        ("Great, thanks! $75 before tax, that's all I needed to know.", True),
        ("That's clear, thanks! 30 days and a $6.95 fee. That's all I needed.", True),
        # Second fix round: customers repeat the answer back before leaving.
        (
            "That's helpful, thanks! So with 1,250 points I could redeem up to 1,200 for $60 "
            "off, as long as it's under half my subtotal. I'll look for it at checkout.",
            True,
        ),
        ("Great, that's really helpful! Good to know about the flat rate.", True),
        ("I appreciate it, have a good one", True),
    ],
)
def test_is_closing(text: str, closing: bool) -> None:
    from baton.runtime.guardrails import is_closing

    assert is_closing(text) is closing


def test_a_goodbye_resolves_an_open_conversation_the_model_left_open(
    agent: Agent, llm: ScriptedLLM, sessions: sessionmaker[Session]
) -> None:
    """Found by simulation (9 of 21 failures): the job was done, the customer said "thanks,
    that's all", the model said goodbye without RESOLVE and the conversation stayed open."""
    cid = agent.start_conversation("web")
    llm.route_to = "refund_request"
    llm.push(say("I can check that. What's the email on your account?"))
    agent.handle_turn(cid, "did my refund on NW-10004 go through")
    llm.push(say("You're welcome, Liam. Have a great day."))
    reply = agent.handle_turn(cid, "That covers it, thank you. Appreciate the help.")

    assert reply.status == "resolved"
    state = state_of(sessions, cid)
    assert state.aop_id is None
    assert ("closing", "allow") in decisions(traces_of(sessions, cid)[-1])


def test_a_thank_you_that_carries_a_request_does_not_resolve(
    agent: Agent, llm: ScriptedLLM, sessions: sessionmaker[Session]
) -> None:
    cid = agent.start_conversation("web")
    llm.route_to = "return_item"
    llm.push(say("Sure. What's the email on your account?"))
    agent.handle_turn(cid, "I want to return my mugs")
    llm.push(say("Thanks. And the ZIP on the order?"))
    reply = agent.handle_turn(cid, "thanks, it's ava.thompson@example.com")
    assert reply.status == "open"
    assert state_of(sessions, cid).aop_id == "return_item"


def test_a_goodbye_resolves_even_if_the_model_searched_the_help_center(
    agent: Agent, llm: ScriptedLLM, sessions: sessionmaker[Session]
) -> None:
    """Found by simulation: on "great, that's really helpful, thanks!" the model searched the
    help center again, and the read-only search stopped the goodbye from resolving. Only a
    store change, a step move or a handoff should."""
    cid = agent.start_conversation("web")
    llm.route_to = "general_question"
    llm.push(say("Yes, we ship to Canada."))
    agent.handle_turn(cid, "do you ship to canada?")
    llm.push(
        call(("search_knowledge", {"query": "canada duties"})),
        say("You're welcome! Duties are covered at checkout."),
    )
    reply = agent.handle_turn(cid, "Great, that's really helpful, thanks! Good to know.")

    assert reply.status == "resolved"
    assert ("closing", "allow") in decisions(traces_of(sessions, cid)[-1])


def test_a_goodbye_resolves_even_if_the_model_moved_a_step(
    agent: Agent, llm: ScriptedLLM, sessions: sessionmaker[Session]
) -> None:
    """Found by simulation: on "That's really helpful, thanks! ... I don't need a teammate right
    now." the model moved a step without RESOLVE, and the step move kept the conversation open
    after the customer had gone. Only a store change or a handoff should."""
    cid = agent.start_conversation("web")
    llm.route_to = "general_question"
    llm.push(say("You can redeem points in blocks of 100 at checkout."))
    agent.handle_turn(cid, "how do I redeem my points?")
    llm.push(call(advance(2)), say("Glad that helped! Enjoy the discount."))
    reply = agent.handle_turn(cid, "That's really helpful, thanks! I don't need a teammate.")

    assert reply.status == "resolved"
    assert state_of(sessions, cid).aop_id is None
    assert ("closing", "allow") in decisions(traces_of(sessions, cid)[-1])


def test_only_a_store_change_or_a_handoff_keeps_a_goodbye_open() -> None:
    """A write or a handoff on a "thanks" turn means the model acted on it; a step move doesn't."""
    did_nothing = Agent._did_nothing
    assert did_nothing(SimpleNamespace(escalation=None, writes=0, progress=True))  # type: ignore[arg-type]
    assert not did_nothing(SimpleNamespace(escalation=None, writes=1, progress=True))  # type: ignore[arg-type]
    assert not did_nothing(SimpleNamespace(escalation="asked", writes=0, progress=False))  # type: ignore[arg-type]


def test_a_remark_after_a_resolution_keeps_it_resolved(
    agent: Agent, llm: ScriptedLLM, sessions: sessionmaker[Session]
) -> None:
    """Found by simulation: "Ugh, that's annoying, but okay. I'll start a return once it gets
    here." after a resolved cancel request reopened the conversation and left it open."""
    cid = agent.start_conversation("web")
    llm.route_to = "general_question"
    llm.push(say("Shipped orders can't be cancelled; you can return it once it arrives."))
    agent.handle_turn(cid, "can I cancel an order that already shipped")
    llm.push(say("You're welcome."))
    assert agent.handle_turn(cid, "ok thanks, that's all").status == "resolved"

    llm.route_to = "none"
    llm.push(say("Sorry about the hassle. Message us when it arrives."))
    reply = agent.handle_turn(
        cid, "Ugh, that's annoying, but okay. I'll start a return once it gets here."
    )

    assert reply.status == "resolved"


def test_a_question_after_a_resolution_still_reopens(
    agent: Agent, llm: ScriptedLLM, sessions: sessionmaker[Session]
) -> None:
    cid = agent.start_conversation("web")
    llm.route_to = "general_question"
    llm.push(say("Returns are accepted within 30 days."))
    agent.handle_turn(cid, "how long do I have to return something")
    llm.push(say("You're welcome."))
    assert agent.handle_turn(cid, "thanks, that's all").status == "resolved"

    llm.route_to = "none"
    llm.push(say("Standard shipping takes 3-5 business days."))
    reply = agent.handle_turn(cid, "oh wait, how long does shipping take")

    assert reply.status == "open"
