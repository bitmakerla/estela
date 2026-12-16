const HtmlWebPackPlugin = require("html-webpack-plugin");
const ESLintPlugin = require("eslint-webpack-plugin");
const Dotenv = require("dotenv-webpack");
const path = require("path");
const fs = require("fs");
const crypto = require("crypto");

// The Bitmaker service rail, when the CI build put public/rail.js: emitted as rail.<hash>.js, a
// new name for every new rail, because nginx caches .js for a year. nginx/njs/bitmaker-rail.js
// finds it by that name. During a rollout an old pod answers a new name with a 404 (never cached,
// gone on a reload), not with its old rail cached under the new name.
const RAIL_JS = path.resolve(__dirname, "public/rail.js");
const railPlugin = {
    apply(compiler) {
        compiler.hooks.thisCompilation.tap("BitmakerRail", (compilation) => {
            compilation.hooks.processAssets.tap(
                { name: "BitmakerRail", stage: compiler.webpack.Compilation.PROCESS_ASSETS_STAGE_ADDITIONAL },
                () => {
                    const source = fs.readFileSync(RAIL_JS);
                    const hash = crypto.createHash("sha1").update(source).digest("hex").slice(0, 12);
                    // As built from its tag: already minified, so webpack leaves it byte for byte.
                    compilation.emitAsset(`rail.${hash}.js`, new compiler.webpack.sources.RawSource(source), {
                        minimized: true,
                    });
                },
            );
        });
    },
};

module.exports = (env) => {
    return {
        entry: "./src/index.ts",
        devtool: "inline-source-map",
        output: {
            // nginx caches .js for a year; a new name on every change makes browsers fetch the new build.
            filename: "[name].[contenthash].js",
            publicPath: env.publicPath ? `${env.publicPath}` : "http://localhost:3000/",
        },

        resolve: {
            alias: {
                ExternalComponents: path.resolve(__dirname, "src/defaultComponents"),
            },
            extensions: [".tsx", ".ts", ".jsx", ".js", ".json"],
        },

        devServer: {
            port: 3000,
            historyApiFallback: true,
        },

        module: {
            rules: [
                {
                    test: /\.m?js/,
                    type: "javascript/auto",
                    resolve: {
                        fullySpecified: false,
                    },
                },
                {
                    test: /\.(css|s[ac]ss)$/i,
                    use: ["style-loader", "css-loader", "postcss-loader", "sass-loader"],
                },
                {
                    test: /\.(ts|tsx|js|jsx)$/,
                    exclude: /node_modules/,
                    use: {
                        loader: "babel-loader",
                    },
                },
                {
                    test: /\.svg$/,
                    use: [
                        {
                            loader: "babel-loader",
                        },
                        {
                            loader: "@svgr/webpack",
                            options: { babel: false, icon: true },
                        },
                    ],
                },
                { test: /\.json$/, type: "json" },
            ],
        },

        plugins: [
            new HtmlWebPackPlugin({
                template: "./public/index.html",
                favicon: "./public/favicon.ico",
            }),
            new Dotenv({
                path: env.production ? ".env.production" : ".env.development",
            }),
            new ESLintPlugin({
                extensions: ["js", "jsx", "ts", "tsx"],
            }),
            ...(fs.existsSync(RAIL_JS) ? [railPlugin] : []),
        ],
    };
};
