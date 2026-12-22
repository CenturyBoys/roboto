// Fundo tileável "torre de controle" (parecer do UX): motivo RADAR/CONSTELAÇÃO — dominante são PONTOS
// (ponto não tem direção → nunca lê como "grade"), poeira de LUZ clara em opacidade baixíssima (sutil
// no tema escuro). Tile 220×220. É o fundo ÚNICO de TODAS as telas (setup, config, chat, monitor…) —
// aplicado uma vez no painel principal do AppShell; texto/cards ficam sempre sobre superfície opaca.
const svg =
  "<svg xmlns='http://www.w3.org/2000/svg' width='220' height='220' viewBox='0 0 220 220'>" +
  "<g fill='#9fb0d6' fill-opacity='0.16'>" +
  "<circle cx='18' cy='30' r='1.6'/><circle cx='52' cy='14' r='2.2'/><circle cx='96' cy='40' r='1.3'/>" +
  "<circle cx='140' cy='22' r='2.4'/><circle cx='186' cy='36' r='1.6'/><circle cx='210' cy='70' r='2'/>" +
  "<circle cx='30' cy='78' r='2.6'/><circle cx='72' cy='96' r='1.4'/><circle cx='120' cy='84' r='2'/>" +
  "<circle cx='164' cy='104' r='1.5'/><circle cx='200' cy='120' r='2.2'/><circle cx='44' cy='140' r='1.7'/>" +
  "<circle cx='88' cy='160' r='2.4'/><circle cx='132' cy='148' r='1.4'/><circle cx='176' cy='172' r='2'/>" +
  "<circle cx='108' cy='206' r='2.2'/></g>" +
  "<g stroke='#9fb0d6' stroke-width='1.1' fill='none' stroke-opacity='0.11'>" +
  "<path d='M52 14 L96 40 M120 84 L164 104 M88 160 L132 148 M18 30 L30 78'/>" +
  "<circle cx='30' cy='78' r='11'/><circle cx='30' cy='78' r='5'/>" +
  "<path d='M184 36 h5 M186.5 33.5 v5'/></g></svg>"

export const BOARD_TILE = `url("data:image/svg+xml,${encodeURIComponent(svg)}")`
