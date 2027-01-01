## 任务 / Task

<!-- 清单编号、关联 Issue 和前置 PR。部分完成用 Refs，全部完成用 Closes。 -->
<!-- Roadmap ID, issue and prerequisite PRs. Use Refs for partial work and Closes when complete. -->

## 改动 / Change

## 依据 / Source of the facts

## 验证 / Verification

<!-- 环境、提交、命令、成功与失败用例、跳过项及原因。只附脱敏摘要。 -->
<!-- Environment, revision, commands, positive and negative cases, skips and reasons. Redact logs. -->

- [ ] `python3 tools/check.py`
- [ ] `python3 ../UniXNU/scripts/porting-record.py check --device . --base origin/main`
- [ ] 代码改动已更新 `porting.toml` / porting record updated for code changes
- [ ] 新行为有测试，去掉改动后会失败 / new tests fail without the change
- [ ] 分开报告模拟、编译、QEMU 和真机结果 / separate simulation, build, QEMU and phone results
- [ ] 整项完成时同步清单和后续任务，功能变化同步中英文 README / update completed and unblocked tasks, and both READMEs for feature changes
