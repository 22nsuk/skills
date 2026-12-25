import fs from "node:fs";

export const page = fs.readFileSync(new URL("../page/index.html", import.meta.url), "utf8").replaceAll("\r\n", "\n");
/** The last of some functions and constants of the page, which need nothing else from it. */
export const fromPage = (...names) => new Function(`${names.map((name) =>
  page.match(new RegExp(`^(function ${name}\\([\\s\\S]*?^}|const ${name} = [\\s\\S]*?;$)`, "m"))[0]).join("\n")}; return ${names.at(-1)};`)();
