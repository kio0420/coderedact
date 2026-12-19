// Banana types
type Fruit = "banana" | "apple";
const pick: Fruit = "banana";
enum Kind {
  A = "Banana",
}
export function isBanana(x: string): x is Fruit {
  return x === "banana";
}
export { pick, Kind };
