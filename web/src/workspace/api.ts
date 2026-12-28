// Stable imports for workspace screens. All clients share one in-memory transport.
import { planningApi } from "./clients/planning";
import { scenariosApi } from "./clients/scenarios";
export {
  ApiError,
  download,
  downloadArtifact,
  liveClient,
  setServiceToken,
} from "./clients/transport";
export * from "./clients/decision";
export * from "./clients/planning";
export * from "./clients/process";
export * from "./clients/scenarios";

export const workspaceApi = { ...scenariosApi, ...planningApi };
