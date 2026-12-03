import { expect, test } from "vitest";
import { action, actor, label, money, number, percent } from "./format";

test("labels read as words", () => {
  expect(label("awaiting_decision")).toBe("Awaiting decision");
});

test("money is in US dollars with cents", () => {
  expect(money(1250)).toBe("$1,250.00");
  expect(money(1.8)).toBe("$1.80");
  expect(money(null)).toBe("–");
});

test("rates and numbers show a dash when missing", () => {
  expect(percent(0.875)).toBe("88%");
  expect(percent(null)).toBe("–");
  expect(number(7.25)).toBe("7.3");
  expect(number(0.832, 2)).toBe("0.83");
  expect(number(null)).toBe("–");
});

test("an action reads as a call with its parameters", () => {
  expect(
    action({
      name: "toggle_feature_flag",
      params: { service: "checkout", flag: "new-cart", enabled: false },
    }),
  ).toBe("toggle_feature_flag(service=checkout, flag=new-cart, enabled=false)");
});

test("people are named, the agent and IncidentMesh by role", () => {
  expect(actor({ type: "human", id: "Ana" })).toBe("Ana");
  expect(actor({ type: "agent", id: "investigator" })).toBe("Agent");
  expect(actor({ type: "system", id: "incimesh" })).toBe("IncidentMesh");
});
