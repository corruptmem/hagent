import { useQuery } from "@tanstack/react-query";
import { modelCatalogueQuery } from "../api/queries";
import type { Provider } from "../api/types";

/**
 * A datalist of the catalogue models of one provider, for a free-text model
 * input (`list={id}`). It shows nothing while the catalogue loads or fails:
 * the input still takes any text.
 */
export function ModelSuggestions({
  id,
  provider,
}: {
  id: string;
  provider: Provider;
}) {
  const catalogue = useQuery(modelCatalogueQuery(provider));
  return (
    <datalist id={id}>
      {(catalogue.data?.models ?? []).map((m) => (
        <option key={m.model} value={m.model}>
          {m.name ?? undefined}
        </option>
      ))}
    </datalist>
  );
}
