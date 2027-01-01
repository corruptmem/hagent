import { Catalog } from "@a2ui/web_core";
import {
  SliderApi,
  CommonSchemas,
  FormatCurrencyImplementation,
  FormatDateImplementation,
  FormatNumberImplementation,
  FormatStringImplementation,
  IndexImplementation,
  OpenUrlApi,
  PluralizeImplementation,
  V10_VALIDATION_FUNCTION_IMPLEMENTATIONS,
} from "@a2ui/web_core/v1_0";
import { z } from "zod";

export const HAGENT_CATALOG_ID = "https://hagent.local/catalogs/chat/v1.json";
export { SliderApi };

export const CardApi = {
  name: "Card",
  schema: z
    .object({
      child: CommonSchemas.Child,
      weight: z.number().optional(),
    })
    .strict(),
};

export const ColumnApi = {
  name: "Column",
  schema: z
    .object({
      children: CommonSchemas.ChildList,
      justify: z
        .enum([
          "start",
          "center",
          "end",
          "spaceBetween",
          "spaceAround",
          "spaceEvenly",
          "stretch",
        ])
        .optional(),
      align: z.enum(["start", "center", "end", "stretch"]).optional(),
      weight: z.number().optional(),
    })
    .strict(),
};

export const RowApi = {
  name: "Row",
  schema: z
    .object({
      children: CommonSchemas.ChildList,
      justify: z
        .enum([
          "start",
          "center",
          "end",
          "spaceBetween",
          "spaceAround",
          "spaceEvenly",
          "stretch",
        ])
        .optional(),
      align: z.enum(["start", "center", "end", "stretch"]).optional(),
      weight: z.number().optional(),
    })
    .strict(),
};

export const ListApi = {
  name: "List",
  schema: z
    .object({
      children: CommonSchemas.ChildList,
      direction: z.enum(["vertical", "horizontal"]).optional(),
      align: z.enum(["start", "center", "end", "stretch"]).optional(),
      weight: z.number().optional(),
    })
    .strict(),
};

export const TextApi = {
  name: "Text",
  schema: z
    .object({
      text: CommonSchemas.DynamicString,
      variant: z
        .enum(["h1", "h2", "h3", "h4", "h5", "caption", "body"])
        .optional(),
      weight: z.number().optional(),
    })
    .strict(),
};

export const LinkApi = {
  name: "Link",
  schema: z
    .object({
      label: CommonSchemas.DynamicString,
      url: CommonSchemas.DynamicString,
      weight: z.number().optional(),
    })
    .strict(),
};

export const DividerApi = {
  name: "Divider",
  schema: z
    .object({
      axis: z.enum(["horizontal", "vertical"]).optional(),
      weight: z.number().optional(),
    })
    .strict(),
};

export const ButtonApi = {
  name: "Button",
  allowedChildren: ["Text"],
  schema: z
    .object({
      "@checks": z.array(CommonSchemas.CheckRule).optional(),
      child: CommonSchemas.Child,
      variant: z.enum(["default", "primary", "borderless"]).optional(),
      action: CommonSchemas.Action,
      weight: z.number().optional(),
    })
    .strict(),
};

export const ChoicePickerApi = {
  name: "ChoicePicker",
  schema: z
    .object({
      "@checks": z.array(CommonSchemas.CheckRule).optional(),
      label: CommonSchemas.DynamicString.optional(),
      variant: z.enum(["multipleSelection", "mutuallyExclusive"]).optional(),
      options: z.array(
        z.object({
          label: CommonSchemas.DynamicString,
          value: z.string(),
        }),
      ),
      value: CommonSchemas.DynamicStringList,
      displayStyle: z.enum(["checkbox", "chips"]).optional(),
      weight: z.number().optional(),
    })
    .strict(),
};

export const MetricApi = {
  name: "Metric",
  schema: z
    .object({
      label: CommonSchemas.DynamicString,
      value: CommonSchemas.DynamicString,
      detail: CommonSchemas.DynamicString.optional(),
      status: CommonSchemas.DynamicString.optional(),
      tone: z
        .enum(["neutral", "info", "success", "warning", "error"])
        .optional(),
      weight: z.number().optional(),
    })
    .strict(),
};

export const LineChartApi = {
  name: "LineChart",
  schema: z
    .object({
      title: CommonSchemas.DynamicString.optional(),
      seriesLabel: CommonSchemas.DynamicString.optional(),
      unit: CommonSchemas.DynamicString.optional(),
      target: CommonSchemas.DynamicNumber.optional(),
      targetLabel: CommonSchemas.DynamicString.optional(),
      points: CommonSchemas.DynamicValue,
      weight: z.number().optional(),
    })
    .strict(),
};

export const functions = [
  ...V10_VALIDATION_FUNCTION_IMPLEMENTATIONS.filter(
    (fn) => fn.name !== "regex",
  ),
  FormatStringImplementation,
  FormatNumberImplementation,
  FormatCurrencyImplementation,
  FormatDateImplementation,
  PluralizeImplementation,
  IndexImplementation,
];

export const components = [
  CardApi,
  ColumnApi,
  RowApi,
  ListApi,
  TextApi,
  LinkApi,
  DividerApi,
  ButtonApi,
  ChoicePickerApi,
  SliderApi,
  MetricApi,
  LineChartApi,
];

export function catalogDocument() {
  return new Catalog(HAGENT_CATALOG_ID, "1.0", components, [
    ...functions,
    OpenUrlApi,
  ]).toJson();
}
