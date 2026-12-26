import { useMutation } from "@tanstack/react-query";
import { download, workspaceApi } from "./api";
import { Icon } from "./Icons";

const contracts = {
  "openapi.json": workspaceApi.openApi,
  "twinflow-scenario.schema.json": workspaceApi.scenarioSchema,
  "twinflow-erp.schema.json": async () =>
    (await workspaceApi.erpSchema()).json_schema,
  "twinflow-planning-capabilities.json": workspaceApi.planningCapabilities,
};

type Contract = keyof typeof contracts;

const labels: Record<Contract, string> = {
  "openapi.json": "OpenAPI specification",
  "twinflow-scenario.schema.json": "Scenario schema",
  "twinflow-erp.schema.json": "ERP snapshot schema",
  "twinflow-planning-capabilities.json": "Planning capabilities",
};

export function ContractDownloads() {
  const exportContract = useMutation({
    mutationFn: async (file: Contract) => {
      download(file, JSON.stringify(await contracts[file](), null, 2));
    },
  });
  return (
    <>
      <div className="ws-actions">
        {(Object.keys(contracts) as Contract[]).map((file) => (
          <button
            className="ws-button"
            key={file}
            disabled={exportContract.isPending}
            onClick={() => exportContract.mutate(file)}
          >
            <Icon name="down" size={15} />
            {exportContract.isPending && exportContract.variables === file
              ? "Downloading…"
              : labels[file]}
          </button>
        ))}
      </div>
      {exportContract.error && (
        <p role="alert">{exportContract.error.message}</p>
      )}
    </>
  );
}
