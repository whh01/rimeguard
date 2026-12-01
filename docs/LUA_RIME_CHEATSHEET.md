# Lua & Rime (`librime-lua`) 5 分钟速查卡

写静态分析器前，不需要精通整个 Lua，掌握下面这 **8 个核心知识点** 就覆盖了真实 Rime 脚本 95% 的写法。

---

## 1. 变量作用域：默认全局！
```lua
local x = 10   -- 局部变量（词法作用域，最常用）
y = 20         -- 没有 local 就是全局变量！（Rime 中极易造成全局污染）
```
* 未赋值的变量值都是 `nil`。

## 2. 真假值规则（极其重要，直接影响 Nil 分支精化）
在 Lua 中，**只有 `false` 和 `nil` 为假**；数字 `0` 和空字符串 `""` 都是**真**！
```lua
if x then
    -- True 分支：x 一定不是 nil（且不是 false）=> NonNil
else
    -- False 分支：x 可能是 nil 或 false（不能直接断定一定是 Nil，除非是 if x ~= nil）
end
```

## 3. `and` / `or` 返回的是“值”，不是布尔值！
这是 Rime 脚本里出现频率极高的防御性写法：
```lua
-- 短路默认值：如果 a 为 nil/false，则返回 "default"，否则返回 a
local name = a or "default"   -- 即使 a 是 MaybeNil，name 也是 NonNil！

-- 安全链式访问：如果 seg 为 nil/false，返回 nil；否则返回 seg.start
local s = seg and seg.start
```
**对分析器的意义**：必须在降级为 CFG 时把 `a or b` / `a and b` 拆成真正的条件分支，否则会爆大量误报。

## 4. 万物皆 `table`（表）
Lua 没有单独的数组、字典、类，全部用 `{}` 表示：
```lua
local M = {}               -- 空表（常见模块导出表）
M.key = "value"            -- 等价于 M["key"] = "value"
local arr = { "a", "b" }   -- 下标从 1 开始！arr[1] == "a"
```
访问不存在的字段不会报错，而是静默返回 `nil`；**但对 `nil` 再取字段（`nil.foo`）会直接崩溃**：`attempt to index a nil value`。

## 5. 冒号语法糖 `:`（面向对象的核心）
```lua
function M:foo(a)          -- 等价于 function M.foo(self, a)
    return self.bar + a
end

obj:foo(1)                 -- 等价于 obj.foo(obj, 1)
```
**对分析器的意义**：脱糖时如果接收者是表达式 `get_obj():foo(1)`，要先存进临时变量 `t = get_obj(); t.foo(t, 1)`，避免重复求值。

## 6. 多返回值与多重赋值
```lua
local f, err = io.open(path, "r")   -- 成功返回 (file, nil)，失败返回 (nil, err_msg)
if not f then return end            -- 早退守卫：后面 f 一定是 NonNil
```

## 7. 模块导入 `require`
```lua
local utils = require("my_utils")   -- 对应加载 lua/my_utils.lua 返回的表 M
return M                            -- 文件末尾把模块表返回给宿主或调用方
```

## 8. 一个最典型的 Rime Lua 插件长什么样？
Rime 的 Lua 插件通常是一个包含 `init`、`func`、`fini` 的模块表（或直接返回一个函数）：
```lua
local M = {}

-- 冷路径：方案加载时执行一次，把共享状态挂到 env 上
function M.init(env)
    env.config_path = rime_api.get_user_data_dir() .. "/custom.txt"
    env.cache = {}
end

-- 热路径：每次敲键盘都会同步触发！
-- filter: (input, env) | translator: (input, seg, env) | processor: (key, env)
function M.func(input, env)
    for cand in input:iter() do     -- 流式遍历候选词
        if cand.text ~= "" then
            yield(cand)             -- 边处理边吐出候选词（不能全塞进表再吐，会卡顿！）
        end
    end
end

-- 冷路径：方案卸载时清理资源
function M.fini(env)
    env.cache = nil
end

return M
```
这就是为什么我们需要 **Lifecycle Harness** 把 `init(env)` 和 `func(..., env)` 串在同一个 `env` 对象下分析。
