import { readFileSync } from "node:fs";
import { fileURLToPath } from "node:url";
import { describe, expect, it } from "vitest";
import { canonicalJson, sha256Bytes } from "../canonical-json";
import { createPublicPianoformProtocol } from "../benchmark/freeze-public-pianoform-protocol";
import { verifyFrozenProtocol } from "../benchmark/verify-protocol";

describe("public pianoform protocol freezer", () => {
  it("freezes the standard holdout manifest and the supported engine environments", () => {
    const manifestBytes = new TextEncoder().encode(canonicalJson(standardHoldoutManifest()));
    const protocol = createPublicPianoformProtocol({
      manifestBytes,
      benchmarkCommit: "8c00cb6",
      frozenAt: "2026-08-12T12:00:00.000Z",
      audiverisVersion: "5.11.0",
      builderSourceBytes: new TextEncoder().encode("builder source"),
      legatoEnvironment: legatoEnvironment(),
      rokotEnvironment: rokotEnvironment(),
    });
    const protocolBytes = new TextEncoder().encode(canonicalJson(protocol));

    expect(protocol.manifestSha256).toBe(sha256Bytes(manifestBytes));
    expect(protocol.engines.map((engine) => engine.id)).toEqual(["audiveris", "legato", "rokot"]);
    expect(protocol.builder).toEqual({
      id: "build_public_pianoform_benchmark.py",
      version: "1.0.0",
      sourceSha256: sha256Bytes(new TextEncoder().encode("builder source")),
    });
    for (const engineId of ["audiveris", "legato", "rokot"]) {
      expect(
        verifyFrozenProtocol(protocolBytes, {
          protocolSha256: sha256Bytes(protocolBytes),
          manifestSha256: sha256Bytes(manifestBytes),
          engineId,
          preprocess: "none",
        }).status,
      ).toBe("frozen");
    }
  });

  it("accepts the checked-in LEGATO 2 and Rokot environment manifests", () => {
    const manifestBytes = new TextEncoder().encode(canonicalJson(standardHoldoutManifest()));
    const legatoEnvironmentJson: unknown = JSON.parse(
      readFileSync(fileURLToPath(new URL("../../engines/legato-environment.json", import.meta.url)), "utf8"),
    );
    const rokotEnvironmentJson: unknown = JSON.parse(
      readFileSync(fileURLToPath(new URL("../../engines/rokot-environment.json", import.meta.url)), "utf8"),
    );

    const protocol = createPublicPianoformProtocol({
      manifestBytes,
      benchmarkCommit: "8c00cb6",
      frozenAt: "2026-12-05T06:00:00.000Z",
      audiverisVersion: "5.11.0",
      builderSourceBytes: new TextEncoder().encode("builder source"),
      legatoEnvironment: legatoEnvironmentJson,
      rokotEnvironment: rokotEnvironmentJson,
    });

    expect(protocol.engines.find((engine) => engine.id === "legato")?.parameters).toMatchObject({
      pdfDpi: 200,
      yoloConf: 0.7,
      yoloImgsz: 640,
      inferenceDtypeCuda: "float16",
      inferenceDtypeCpu: "config",
    });
  });

  it("rejects a manifest that is not the standard holdout profile", () => {
    const manifest = standardHoldoutManifest();
    manifest.execution.profile = "quick";

    expect(() =>
      createPublicPianoformProtocol({
        manifestBytes: new TextEncoder().encode(canonicalJson(manifest)),
        benchmarkCommit: "8c00cb6",
        frozenAt: "2026-08-12T12:00:00.000Z",
        audiverisVersion: "5.11.0",
        builderSourceBytes: new Uint8Array(),
        legatoEnvironment: legatoEnvironment(),
        rokotEnvironment: rokotEnvironment(),
      }),
    ).toThrow("standard holdout");
  });
});

function standardHoldoutManifest() {
  const manifestItems = [...items("contract", 5), ...items("oracle-system", 36), ...items("full-page", 4)];
  return {
    schemaVersion: "1.0.0" as const,
    corpusId: "public-pianoform-v1-standard-holdout",
    protocolVersion: "1.0.0",
    execution: {
      profile: "standard" as "quick" | "standard",
      maxTotalWallTimeMs: 3_600_000,
      repeatItemIds: manifestItems
        .filter((item) => item.benchmarkSuite === "oracle-system")
        .slice(0, 6)
        .map((item) => item.id),
    },
    items: manifestItems,
  };
}

function items(suite: "contract" | "oracle-system" | "full-page", count: number) {
  return Array.from({ length: count }, (_, index) => ({
    id: `${suite}-${index}`,
    workId: `${suite}-work-${index}`,
    variantId: "source",
    split: "holdout" as const,
    category: suite,
    benchmarkSuite: suite,
    input: { path: `${suite}/${index}.pdf`, sha256: "a".repeat(64) },
    groundTruth: { path: `${suite}/${index}.musicxml`, sha256: "b".repeat(64), format: "musicxml" as const },
    license: { id: "test", source: "https://example.com" },
  }));
}

function legatoEnvironment() {
  return {
    engine: { id: "legato", revision: "legato-revision" },
    model: { sha256: "d".repeat(64), segmenterSha256: "c".repeat(64) },
    runtime: { inferenceDtype: { cuda: "float16", cpu: "config" } },
    preprocess: { maxPdfPages: 32, pdfDpi: 200, yoloConf: 0.7, yoloImgsz: 640 },
    decoder: { maxLength: 2048, numBeams: 1, repetitionPenalty: 1.1 },
  };
}

function rokotEnvironment() {
  return {
    engine: { id: "rokot", revision: "rokot-revision" },
    model: { sha256: "e".repeat(64) },
    visionProjector: { sha256: "f".repeat(64) },
    runtime: { llamaCppBuild: "b10200", abcConverter: "abc-xml-converter==1.0.1" },
    decoder: { temperature: 0, maxNewTokens: 1600, reasoning: "off", concurrency: 1 },
  };
}
