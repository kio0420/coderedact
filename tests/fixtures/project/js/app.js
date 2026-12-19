import helper from "./banana-helper.js";

// banana helpers
/**
 * Multi-line
 * Banana block
 */
const re1 = /\bbanana+/gi;
const re2 = new RegExp("^banana\\d+$");
const bad = /ban(ana)?/;
const s = `Hello ${name}, banana time`;
const t = 'Banana\n';
const u = "ｂａｎａｎａ";
const obj = { "banana": 1, key: "banana" };
if (s.includes("banana")) {
  console.log("%s banana", t); // eslint-disable-line no-console
}
const zh = "香蕉皮";
const ok = "香蕉船";
const long = "really big banana bunch";
export default { re1, re2, bad, obj, zh, ok, long, u, helper };
