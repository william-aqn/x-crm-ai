import type {PluginHandlerContext} from "@getpaseo/plugin/server";

export async function defaultCodexModel(paseo:PluginHandlerContext["paseo"],cwd:string) {
  const {models} = await paseo.providers.listModels("codex",{cwd});
  const available = models?.filter(model=>model.isSelectable!==false)??[];
  return (available.find(model=>model.isDefault)??available[0])?.id;
}
