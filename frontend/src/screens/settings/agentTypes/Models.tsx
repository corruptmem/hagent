import { useQueries } from "@tanstack/react-query";
import { modelCatalogueQuery } from "../../../api/queries";
import { PROVIDERS, type ScopedSettings } from "../../../api/types";
import { NOTES, SETTINGS_SECTIONS as SECTION } from "../../../help";
import { SettingCard } from "../parts";
import { ModelSet } from "./ModelSet";
import { ANY_MODEL, parsePattern, splitPattern } from "./modelEntries";

/** The models that the agents of the type may use. */
export function ModelsPage({ data }: { data: ScopedSettings }) {
  return (
    <SettingCard title={SECTION.models.title} help={SECTION.models.intro}>
      <AllowedModels data={data} />
    </SettingCard>
  );
}

/** The model keys of the catalogue, for the box of the allowed models. */
function KeySuggestions({ id }: { id: string }) {
  const lists = useQueries({
    queries: PROVIDERS.map((p) => modelCatalogueQuery(p)),
  });
  return (
    <datalist id={id}>
      {PROVIDERS.flatMap((provider, index) =>
        (lists[index]?.data?.models ?? []).map((m) => (
          <option key={`${provider}/${m.model}`}>
            {`${provider}/${m.model}`}
          </option>
        )),
      )}
    </datalist>
  );
}

function AllowedModels({ data }: { data: ScopedSettings }) {
  const stored = data.settings.allowed_models;
  return (
    <ModelSet<string>
      path="allowed_models"
      // An older app can hold an empty list. It also means each model.
      stored={stored?.length ? stored : null}
      defaultValue={data.defaults.allowed_models ?? [ANY_MODEL]}
      defaultText="each model"
      chip={(entry) => ({ key: entry, ...splitPattern(entry) })}
      parse={parsePattern}
      // "*" allows each model, so it is never beside another pattern.
      add={(list, entry) =>
        entry === ANY_MODEL
          ? [entry]
          : [...list.filter((e) => e !== ANY_MODEL), entry]
      }
      remove={(list, index) => {
        const next = list.filter((_, i) => i !== index);
        return next.length ? next : [ANY_MODEL];
      }}
      change={(allowed_models) => ({ allowed_models })}
      placeholder={NOTES.modelAdd}
      suggestions={(id) => <KeySuggestions id={id} />}
    />
  );
}
