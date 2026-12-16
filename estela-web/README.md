<h1 align="center">estela Web</h1>

![version](https://img.shields.io/badge/version-0.1-blue)
![yarn-version](https://img.shields.io/badge/yarn-v1.22.19-blue)
![build](https://img.shields.io/badge/build-passing-brightgreen)

<p align="center" style="margin-top: 20px">
  <a href="https://reactjs.org/" target="_blank" rel="noreferrer"> <img src="https://raw.githubusercontent.com/devicons/devicon/master/icons/react/react-original-wordmark.svg" alt="react" width="40" height="40"/> </a>
  <a href="https://nodejs.org/" target="_blank" rel="noreferrer"> <img src="https://www.vectorlogo.zone/logos/nodejs/nodejs-icon.svg" alt="nodejs" width="40" height="40"/> </a>
</p>

#### The project uses [React Framework](https://reactjs.org) and [Typescript](https://www.typescriptlang.org)

This module introduces users with a friendly interface that interacts with the [estela API 🕷](https://github.com/bitmakerla/estela/tree/main/estela-api) and lets you manage your spiders and scraping projects.

This module allows users to **manage** their scraping projects and data collected from their spiders. This is a graphical alternative to [estela-cli](https://github.com/bitmakerla/estela-cli).

For more information on this module and how to set it up, please refer to our [official documentation 📂](https://estela.bitmaker.la/estela/web/web.html).

## Bitmaker service rail

The bar on the left that jumps to the other Bitmaker products. Deployed, the web server puts it
into the page as it goes out (`nginx/`: `conf.d/bitmaker-rail.conf` and `njs/bitmaker-rail.js`),
when the cluster mounts its list of products at `/etc/bitmaker-rail/services.json`; the app
(`src/shared/bitmakerRail`) then only listens to it. Otherwise the app loads it from the launcher
(`REACT_APP_LAUNCHER_URL`). After changing `nginx/` or `public/index.html`, run `nginx/test.sh`
(CI runs it too).
