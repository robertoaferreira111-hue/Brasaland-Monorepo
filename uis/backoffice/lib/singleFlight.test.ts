import assert from "node:assert/strict";
import { describe, it } from "node:test";
import { createSingleFlight } from "./singleFlight.ts";

describe("createSingleFlight", () => {
  it("shares one run across overlapping callers", async () => {
    const flight = createSingleFlight<number>();
    let runs = 0;
    const run = () =>
      flight(async () => {
        runs += 1;
        await new Promise((resolve) => setTimeout(resolve, 20));
        return runs;
      });
    const [first, second] = await Promise.all([run(), run()]);
    assert.equal(runs, 1);
    assert.equal(first, 1);
    assert.equal(second, 1);
    const third = await run();
    assert.equal(third, 2);
  });
});
