# Third-party components and scope

Build Replay Bench is unofficial and is not affiliated with or endorsed by Grinding Gear Games or Path of Building Community.

The initial task set references Path of Exile 1 skills and mechanics to describe compatibility with a separately installed Path of Building Community engine. Those references are not licensed by this project. The benchmark does not launch, modify or interact with the live game or game client, connect to GGG APIs, or access player accounts.

The package includes benchmark code and local integration glue, not engine source or binaries, game client/data exports, player builds, raw run logs, or credentials. Generated task materials and evaluation artifacts remain on the machine running the benchmark.

Upstream components are installed separately:

- [Path of Building Community notices at the pinned revision](https://github.com/PathOfBuildingCommunity/PathOfBuilding/blob/a41fec6c20f822a658ae5df1273e8c69d5969bac/LICENSE.md)
- [LuaJIT license](https://luajit.org/license.html) and [Lua UTF-8 package](https://luarocks.org/modules/xavier-wang/luautf8)
- [jsonschema package](https://pypi.org/project/jsonschema/)

Do not interpret a benchmark license as permission to redistribute third-party materials or imply any endorsement.
