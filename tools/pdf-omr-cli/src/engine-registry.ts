import { join } from "node:path";
import { fileURLToPath } from "node:url";
import { createAudiverisAdapter } from "./engines/audiveris";
import {
  createLegatoAdapter,
  LEGATO_MODEL_SHA256,
  LEGATO_REPOSITORY_REVISION,
  LEGATO_SEGMENTER_SHA256,
  type LegatoAdapterOptions,
} from "./engines/legato";
import { createRokotAdapter, type RokotAdapterOptions } from "./engines/rokot";
import type { OmrEngineAdapter } from "./engines/types";
import { PdfOmrError } from "./errors";

export type EngineRegistry = {
  get(engineId: string): OmrEngineAdapter;
};

export function resolveBundledLegatoRunnerPath(): string {
  return fileURLToPath(new URL("../engines/legato-runner.py", import.meta.url));
}

export function createProductionEngineRegistry(
  options: Omit<NonNullable<Parameters<typeof createEngineRegistry>[0]>, "legatoSourcePitchCorrection"> = {},
): EngineRegistry {
  // Capture rollout policy per registry; keep CLI/benchmark baselines opt-in.
  return createEngineRegistry({
    ...options,
    legatoSourcePitchCorrection: process.env.PDF_OMR_LEGATO_SOURCE_PITCH_CORRECTION !== "0",
  });
}

export function createEngineRegistry(
  options: {
    audiverisExecutable?: string;
    audiverisEnvironment?: Readonly<Record<string, string>>;
    legato?: LegatoAdapterOptions;
    legatoWorkerMode?: boolean;
    legatoPageContextMode?: "none" | "previous-page-abc";
    legatoSourcePitchCorrection?: boolean;
    rokot?: RokotAdapterOptions;
    environmentFallback?: boolean;
  } = {},
): EngineRegistry {
  return {
    get(engineId) {
      if (engineId === "audiveris") {
        return createAudiverisAdapter({
          executable:
            options.audiverisExecutable ??
            (options.environmentFallback === false ? undefined : process.env.PDF_OMR_AUDIVERIS_EXECUTABLE) ??
            "audiveris",
          ...(options.audiverisEnvironment === undefined ? {} : { environment: options.audiverisEnvironment }),
        });
      }
      if (engineId === "legato") {
        const configured =
          options.legato ?? (options.environmentFallback === false ? undefined : legatoOptionsFromEnvironment());
        if (configured === undefined) {
          throw new PdfOmrError("ENGINE_UNAVAILABLE", "LEGATO environment is not configured", {
            context: { reason: "missing-legato-configuration" },
          });
        }
        const adapter = createLegatoAdapter({
          ...configured,
          ...(options.legatoWorkerMode === undefined ? {} : { workerMode: options.legatoWorkerMode }),
          ...(options.legatoPageContextMode === undefined ? {} : { pageContextMode: options.legatoPageContextMode }),
        });
        // Both hosts already capture this registry per job. Reuse its Python, without a second path/config channel.
        return options.legatoSourcePitchCorrection === true
          ? { ...adapter, pitchCorrectionPython: configured.pythonExecutable }
          : adapter;
      }
      if (engineId === "rokot") {
        const configured =
          options.rokot ?? (options.environmentFallback === false ? undefined : rokotOptionsFromEnvironment());
        if (configured === undefined) {
          throw new PdfOmrError("ENGINE_UNAVAILABLE", "Rokot environment is not configured", {
            context: { reason: "missing-rokot-configuration" },
          });
        }
        return createRokotAdapter(configured);
      }
      {
        throw new PdfOmrError("INVALID_CLI_ARGUMENT", "unknown OMR engine", {
          context: { engineId },
        });
      }
    },
  };
}

export function rokotOptionsFromEnvironment(): RokotAdapterOptions | undefined {
  const llamaCliPath = process.env.PDF_OMR_ROKOT_LLAMA_CLI;
  const modelPath = process.env.PDF_OMR_ROKOT_MODEL;
  const mmprojPath = process.env.PDF_OMR_ROKOT_MMPROJ;
  const abc2xmlPythonPath = process.env.PDF_OMR_ROKOT_ABC2XML_PYTHON;
  if (
    llamaCliPath === undefined ||
    modelPath === undefined ||
    mmprojPath === undefined ||
    abc2xmlPythonPath === undefined
  ) {
    return undefined;
  }
  return { llamaCliPath, modelPath, mmprojPath, abc2xmlPythonPath };
}

export function legatoOptionsFromEnvironment(): LegatoAdapterOptions | undefined {
  const pythonExecutable = process.env.PDF_OMR_LEGATO_PYTHON;
  const repositoryPath = process.env.PDF_OMR_LEGATO_REPOSITORY;
  const modelDirectory = process.env.PDF_OMR_LEGATO_MODEL;
  if (pythonExecutable === undefined || repositoryPath === undefined || modelDirectory === undefined) {
    return undefined;
  }
  return {
    pythonExecutable,
    repositoryPath,
    repositoryRevision: LEGATO_REPOSITORY_REVISION,
    modelPath: join(modelDirectory, "model.safetensors"),
    modelSha256: LEGATO_MODEL_SHA256,
    segmenterSha256: LEGATO_SEGMENTER_SHA256,
    runnerPath: process.env.PDF_OMR_LEGATO_RUNNER ?? resolveBundledLegatoRunnerPath(),
  };
}
