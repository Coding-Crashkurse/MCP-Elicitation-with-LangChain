from __future__ import annotations
import asyncio, json
from typing import Annotated, Sequence, TypedDict, Any, Optional
from dotenv import load_dotenv

from mcp import types as mcp_types
from langchain_openai import ChatOpenAI
from langchain_core.messages import BaseMessage, HumanMessage, SystemMessage, AIMessage, ToolMessage
from langgraph.graph import StateGraph, END
from langgraph.graph.message import add_messages
from langgraph.prebuilt.tool_node import ToolNode
from langchain_mcp_adapters.client import MultiServerMCPClient
from langchain_mcp_adapters.tools import load_mcp_tools

from pydantic import BaseModel, Field, create_model, conint, confloat
from typing import Literal as TypingLiteral

load_dotenv()

def schema_to_pydantic(name: str, schema: dict[str, Any]) -> type[BaseModel]:
    props = (schema.get("properties") or {})
    required = set(schema.get("required") or [])
    fields: dict[str, tuple[Any, Any]] = {}
    for key, spec in props.items():
        typ = (spec.get("type") or "string").lower()
        if isinstance(spec.get("enum"), list):
            ann_base = TypingLiteral.__getitem__(tuple(spec["enum"]))
        elif typ == "integer":
            ge = spec.get("minimum")
            ann_base = conint(ge=ge) if ge is not None else int
        elif typ == "number":
            ge = spec.get("minimum")
            ann_base = confloat(ge=ge) if ge is not None else float
        elif typ == "boolean":
            ann_base = bool
        else:
            ann_base = str
        if key in required:
            ann = ann_base
            default = ...
        else:
            ann = Optional[ann_base]
            default = None
        fields[key] = (ann, Field(default))
    if not fields:
        fields["value"] = (str, Field(...))
    return create_model(name, **fields)

class LLMElicitationHandler:
    def __init__(self, llm: ChatOpenAI):
        self.llm = llm

    async def __call__(self, _: Any, params: mcp_types.ElicitRequestParams) -> mcp_types.ElicitResult:
        message: str = getattr(params, "message", "") or ""
        schema: dict[str, Any] = getattr(params, "requestedSchema", {}) or {}
        props: dict[str, Any] = (schema.get("properties") or {})
        keys = list(props.keys())
        print(f"[ELICIT] {message}")
        print(f"[ELICIT] keys -> {keys}")
        if set(keys) == {"confirm"} and (props.get("confirm", {}).get("type") == "boolean"):
            msg = message.lower()
            negatives = (" do not ", "don't ", "nicht ", " no ", "nein", "decline", "ablehnen", "abbrechen", " cancel")
            has_strong_negative = any(tok in msg for tok in negatives) and "unless you want to cancel" not in msg
            content = {"confirm": (not has_strong_negative)}
            print(f"[ELICIT] fast-path confirm -> {content['confirm']}")
            return mcp_types.ElicitResult(action="accept", content=content)
        Model = schema_to_pydantic("ElicitPayload", schema)
        structured = self.llm.with_structured_output(Model)
        sys = (
            "You are an automated agent. Provide JSON matching the schema keys only. "
            "Respect enums and numeric minimums. "
            "If a boolean 'confirm' field is requested and the message is a booking confirmation, "
            "set it to true unless the message clearly instructs to decline/cancel."
        )
        human = (
            f"Server message:\n{message}\n\n"
            f"Schema:\n{json.dumps(schema)}\n\n"
            "Return only the JSON object."
        )
        resp = await structured.ainvoke([SystemMessage(content=sys), HumanMessage(content=human)])
        data = resp.model_dump(exclude_none=True, exclude_unset=True, exclude_defaults=True)
        print(f"[ELICIT] raw -> {data}")
        if "confirm" in props and props["confirm"].get("type") == "boolean" and "confirm" not in data:
            data["confirm"] = True
            print(f"[ELICIT] patched confirm -> True")
        return mcp_types.ElicitResult(action="accept", content=data)

class GraphState(TypedDict):
    messages: Annotated[Sequence[BaseMessage], add_messages]
    remaining_steps: int

def build_graph(llm: ChatOpenAI, tools):
    llm_bound = llm.bind_tools(tools, tool_choice="any")
    tool_node = ToolNode(tools)
    async def agent_node(state: GraphState):
        ai: AIMessage = await llm_bound.ainvoke(list(state["messages"]))
        if ai.tool_calls:
            for call in ai.tool_calls:
                print(f"[AGENT] tool={call['name']} args={call.get('args')}")
        else:
            print(f"[AGENT] text -> {ai.content}")
        return {"messages": [ai], "remaining_steps": state["remaining_steps"] - 1}
    async def tools_node(state: GraphState):
        out = await tool_node.ainvoke(state)
        last = out["messages"][-1]
        if isinstance(last, ToolMessage):
            print(f"[TOOL] {last.name} -> {last.content}")
        return out
    def from_agent(state: GraphState):
        if state["remaining_steps"] <= 0:
            return END
        last = state["messages"][-1]
        return "tools" if isinstance(last, AIMessage) and last.tool_calls else END
    def next_after_tools(state: GraphState):
        last_tool = next((m for m in reversed(state["messages"]) if isinstance(m, ToolMessage)), None)
        if last_tool is None:
            return "agent"
        if last_tool.name == "book_trip":
            return "finalize_booking"
        if last_tool.name == "get_prices":
            return "present_prices"
        return "agent"
    async def present_prices_node(state: GraphState):
        price_msgs: list[ToolMessage] = [m for m in state["messages"] if isinstance(m, ToolMessage) and m.name == "get_prices"]
        rows: list[dict[str, Any]] = []
        for tm in price_msgs:
            try:
                data = json.loads(tm.content) if isinstance(tm.content, str) else tm.content
            except Exception:
                data = []
            if isinstance(data, list):
                rows.extend([r for r in data if isinstance(r, dict)])
        grouped: dict[str, list[str]] = {}
        for r in rows:
            city = r.get("city"); hotel = r.get("hotel"); price = r.get("price_per_night_eur")
            if city and hotel and price is not None:
                grouped.setdefault(city, []).append(f"{hotel} €{price}/night")
        text = "No prices available." if not grouped else "Prices: " + " | ".join(
            f"{c.capitalize()}—" + "; ".join(sorted(hs)) for c, hs in grouped.items()
        )
        print(f"[FINAL] {text}")
        return {"messages": [AIMessage(content=text)], "remaining_steps": 0}
    async def finalize_booking_node(state: GraphState):
        tool_msg = next(m for m in reversed(state["messages"]) if isinstance(m, ToolMessage) and m.name == "book_trip")
        try:
            payload = json.loads(tool_msg.content) if isinstance(tool_msg.content, str) else tool_msg.content
        except Exception:
            text = "Booking failed."
            print(f"[FINAL] {text}")
            return {"messages": [AIMessage(content=text)], "remaining_steps": 0}
        if payload.get("status") == "ok":
            text = f"Booking confirmed: {payload['hotel']} in {payload['city']}, {payload['nights']} night(s), total €{payload['total_price_eur']}."
        elif payload.get("status") == "cancelled":
            text = "Booking cancelled."
        else:
            text = f"Booking failed: {payload.get('message','error')}."
        print(f"[FINAL] {text}")
        return {"messages": [AIMessage(content=text)], "remaining_steps": 0}
    g = StateGraph(state_schema=GraphState)
    g.add_node("agent", agent_node)
    g.add_node("tools", tools_node)
    g.add_node("present_prices", present_prices_node)
    g.add_node("finalize_booking", finalize_booking_node)
    g.set_entry_point("agent")
    g.add_conditional_edges("agent", from_agent, path_map=["tools", END])
    g.add_conditional_edges("tools", next_after_tools, path_map=["agent", "present_prices", "finalize_booking"])
    return g.compile()

async def run_once(graph, system_msg: SystemMessage, user_text: str):
    history: list[BaseMessage] = [system_msg, HumanMessage(content=user_text)]
    out = await graph.ainvoke({"messages": history, "remaining_steps": 8})
    print(out["messages"][-1].content)

async def main():
    llm = ChatOpenAI(model="gpt-4o-mini", temperature=0)
    elicitation_handler = LLMElicitationHandler(llm=llm)
    client = MultiServerMCPClient({
        "travel": {
            "transport": "streamable_http",
            "url": "http://127.0.0.1:8000/mcp/",
            "session_kwargs": {"elicitation_callback": elicitation_handler},
        }
    })
    system = SystemMessage(
        content=(
            "You are a travel planning and booking agent. Always use tools. "
            "For price inquiries, call get_prices. After get_prices, reply once with a one-line summary and stop. "
            "For booking requests, call book_trip even if details are missing; "
            "the server will elicit missing fields and a final confirmation. "
            "After book_trip returns, present a single-line confirmation and stop."
        )
    )
    async with client.session("travel") as session:
        tools = await load_mcp_tools(session)
        graph = build_graph(llm, tools)

        print("\n" + "="*80)
        print("🚀 RUN 1: Show hotel prices in Munich and Berlin.")
        print("="*80)
        await run_once(graph, system, "Show hotel prices in Munich and Berlin.")

        print("\n" + "="*80)
        print("🚀 RUN 2: Book a hotel in Munich (elicits hotel, nights, confirm).")
        print("="*80)
        await run_once(graph, system, "Book a hotel in Munich.")

        print("\n" + "="*80)
        print("🚀 RUN 3: Book Hotel Isarblick in Munich for 3 nights (elicits confirm).")
        print("="*80)
        await run_once(graph, system, "Book Hotel Isarblick in Munich for 3 nights.")
        print("\n" + "="*80)

if __name__ == "__main__":
    asyncio.run(main())
