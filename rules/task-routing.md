# 通用任务归属与后续工作

任务 ID 表示一次执行，不代表主控会话。family_id 表示原任务及后续工作的组合；parent_id 记录直接上级。

    if user_intent == query:
        find/show/family/status/events only
    elif user_intent == revise_existing_unfinished:
        resolve exact task; notify(id, user_update)
    elif user_explicitly_requests_association_with_existing_task:
        resolve unique user-designated parent; inspect family
        if family has unfinished related child: notify(child, update)
        elif unique finished parent and explicit work intent:
            add --register-task --parent-task parent --kind bug|change|followup --confirm-parent
        else: clarify
    elif user_intent == start_independent_or_retest_or_unlinked_fix:
        add --register-task --kind primary  # no parent, even if reference matches
    else:
        do not register or dispatch

- 查找优先当前明确任务 ID / 已核实外部单号 / 任务名 + 工程。调用 find <query>，family <id>，show <id>。同一外部单号可能匹配多个任务族，不能猜。查到唯一族不等于明确用户要求启动工作。
- --reference 保存实际外部任务单号或原链接，不强制使用任何任务平台，不根据会话、标题或工程名自动生成业务 ID。
- 主控会话可记住当前 ID，但数据库是唯一权威。新会话也按相同查找；未主动进入监督工作流的普通对话不能自动被接管。
- 明确继续已有进行中任务时用 notify；只有用户明确指定归属的后续工作才关联已结束原任务。新任务、取消后再次开始、重测及未明确要求归属的修复默认独立，原任务状态、计时、验收不重开。单号、名称、项目、工作流均不能作为归属授权。--confirm-parent 仅表示本次用户明确授权，不得由模型自行补充。选择实际需要的工作流；原无通讯测试不得默认为正式外发。不同 checkout 需用户确认后才用 --confirm-family-project-change。
- 通用核心只保存任务族关联；工作流可按接口展示关联子任务详情，但不得覆盖原业务记录。
- 同项目和同任务族只允许一个未结束执行任务。若要重测，先核对真正当前目标、已有代码与任务状态；不删除历史。


- 同一单号、同一工程可以有多个独立正式和测试任务。先 find <单号> --roots；只按用户明确的工作流/模式追加 --workflow <ID>；例如业务流程或无通讯测试。不能按最近记录、名称或时间推定正式任务。筛选后仍有多个独立根任务，列出工作流、工程、日期、任务 ID 并询问一次，不登记、不派发。
- 已登记测试任务族的后续保持原测试边界，不能升级为正式外发任务。真正的正式后续必须独立找到原正式任务；没有正式任务就明确新建独立任务，不将测试记录当成正式交付。

- 专项业务截止条件由实际选定工作流规定；核实是否适用，不当作通用生命周期。
