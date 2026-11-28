const { getDefaultConfig } = require('expo/metro-config');
const path = require('path');

// Find the project and workspace directories
const projectRoot = __dirname;
const workspaceRoot = path.resolve(projectRoot, '../..');

const config = getDefaultConfig(projectRoot);

// 1. Watch all files within the monorepo
config.watchFolders = [workspaceRoot];
// 2. Let Metro know where to resolve packages and in what order
config.resolver.nodeModulesPaths = [
  path.resolve(projectRoot, 'node_modules'),
  path.resolve(workspaceRoot, 'node_modules'),
];
// 3. Map the workspace package explicitly. On Windows the node_modules entry for
// @finwerse/shared is a junction that Metro's file crawler does not follow, so a
// local `eas update` / `expo export` could not resolve it ("Unable to resolve module
// @finwerse/shared"). Pointing at the real folder works on every platform.
config.resolver.extraNodeModules = {
  ...(config.resolver.extraNodeModules || {}),
  '@finwerse/shared': path.resolve(workspaceRoot, 'packages/shared'),
};

module.exports = config;
