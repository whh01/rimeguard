# Rime 插件作者的 Lua 速查表

排查空值告警时，先检查条件分支、字段读取和函数返回值。排查按键延迟时，可以直接看[过滤器示例](#8-用过滤器逐个处理候选词)。下列片段中的 `env`、`input` 和 `yield` 由 Rime 提供。

## 1. 用 local 限定变量作用域

给一个没有局部声明的名字赋值，通常会写入全局环境。插件内部的临时变量和模块表宜声明为 `local`，避免同名变量相互影响。

```lua
local M = {}
local selected  -- 尚未赋值，值为 nil
```

## 2. 区分 nil 与 false

Lua 中只有 `false` 和 `nil` 为假。数字 `0` 和空字符串 `""` 都为真。配置项允许显式关闭时，可以只在缺失时补默认值。

```lua
local enabled = config:get_bool("my_filter/enabled")
if enabled == nil then enabled = true end
```

## 3. 用 and 和 or 短路求值

`or` 在左侧为假时才计算右侧。上例若写成 `enabled or true`，用户设置的 `false` 也会变成 `true`。`and` 在左侧为真时才计算右侧。

```lua
local name = config:get_string("my_filter/name") or "default"
local start_pos = seg and seg.start  -- seg 为 nil 或 false 时原样返回该值
```

## 4. 读取嵌套字段前检查中间值

普通表缺少字段时，读取结果为 `nil`。再对这个值取字段会触发运行时错误。带有 `__index` 元方法的表还可能从其他位置取值。

```lua
local options = { names = { "a", "b" } }
local first = options.names[1]  -- 列表构造时从 1 开始编号
local label = options.style and options.style.label
```

## 5. 冒号调用会传入接收者

`obj:foo(1)` 相当于 `obj.foo(obj, 1)`。如果接收者来自函数调用，改写时只调用一次，并检查返回值。

```lua
local obj = get_obj()
if obj then obj.foo(obj, 1) end
```

## 6. 用多重赋值接收错误信息

`io.open` 失败时，第一个返回值为 `nil`。先检查句柄再读取，读取后关闭文件。同步读取可能阻塞按键处理，适合放在初始化或受控的刷新流程中。

```lua
local function read_line(path)
    local f, err = io.open(path, "r")
    if not f then return nil, err end
    local line, read_err = f:read("*l")
    f:close()
    return line, read_err
end
```

## 7. 检查 require 的依赖

```lua
local utils = require("my_utils")
```

如果模块位于 `lua/my_utils.lua`，可以扫描整个 `lua/` 目录，检查调用方与依赖模块。遇到 `INCOMPLETE_SCAN` 时，查看 JSON 中的 `summary.incomplete_reasons`，核对模块路径和运行环境中的额外依赖。

## 8. 用过滤器逐个处理候选词

过滤器的 `func(input, env)` 接收候选流。以下示例在初始化时读取配置，处理候选时复用 `env` 中的值。每找到一个符合条件的候选词就调用 `yield`，无需等到整个候选流遍历结束。

```lua
local M = {}

function M.init(env)
    local config = env.engine.schema.config
    env.skip_empty = config:get_bool("my_filter/skip_empty")
end

function M.func(input, env)
    for cand in input:iter() do
        if not env.skip_empty or cand.text ~= "" then
            yield(cand)
        end
    end
end

function M.fini(env)
    env.skip_empty = nil
end

return M
```

翻译器常用 `func(input, seg, env)`，按键处理器常用 `func(key, env)`。有些插件直接返回一个函数。有关初始化和按键处理的差异，见[文件读取案例](CASE_STUDY.md)。
