import React from "react";
import {
  App as AntdApp,
  AutoComplete,
  Button,
  Empty,
  Input,
  Modal,
  Segmented,
  Skeleton,
  Tag,
  Tooltip,
  Typography,
} from "antd";
import {
  DeleteOutlined,
  EditOutlined,
  EyeOutlined,
  FileTextOutlined,
  FolderOpenOutlined,
  MenuOutlined,
  PushpinOutlined,
  PushpinFilled,
  PlusOutlined,
  ReadOutlined,
  SearchOutlined,
  BoldOutlined,
  CodeOutlined,
  LinkOutlined,
  OrderedListOutlined,
  TableOutlined,
  UnorderedListOutlined,
} from "@ant-design/icons";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";

import { memos } from "@/api/client";
import { extractError } from "@/api/http";
import MarkdownView, { extractHeadings } from "@/components/MarkdownView";
import type { TextAreaRef } from "antd/es/input/TextArea";
import { fromNow } from "@/utils/format";
import type { MemoItem } from "@/api/types";

const ALL_CATEGORY = "__all__";
const UNCATEGORIZED = "__none__";

type ViewMode = "read" | "split" | "edit";

/** Plain-text excerpt for list cards: strip markdown, mask secrets. */
function memoExcerpt(content: string): string {
  let text = content
    .replace(/```[\s\S]*?```/g, " [代码] ")
    .replace(/!\[[^\]]*\]\([^)]*\)/g, " [图片] ")
    .replace(/\[([^\]]+)\]\([^)]*\)/g, "$1")
    .replace(/^#{1,6}\s+/gm, "")
    .replace(/^>\s?/gm, "")
    .replace(/^\s*[-*+]\s+\[[ xX]\]\s+/gm, "")
    .replace(/^\s*[-*+]\s+/gm, "")
    .replace(/^\s*\d+\.\s+/gm, "")
    .replace(/\|/g, " ")
    .replace(/[*_`~]/g, "");
  // Mask credential-looking values so list previews never leak secrets.
  text = text
    .replace(
      /((?:password|passwd|pwd|secret|token|api[_-]?key|access[_-]?key|密码|密钥|口令)\s*[:：=]\s*)\S+/gi,
      "$1••••••",
    )
    .replace(/\b(?:sk|slf|ghp|gho|AKIA)[-_][A-Za-z0-9_-]{8,}\b/g, "••••••")
    .replace(/\b[A-Za-z0-9_\-]{32,}\b/g, "••••••");
  return text.replace(/\s+/g, " ").trim().slice(0, 90);
}

export default function MemoPage() {
  const qc = useQueryClient();
  const { message, modal } = AntdApp.useApp();

  // --- Filter & selection state -------------------------------------------
  const [activeCategory, setActiveCategory] = React.useState<string>(ALL_CATEGORY);
  const [searchQ, setSearchQ] = React.useState("");
  const [activeMemoId, setActiveMemoId] = React.useState<number | null>(null);
  const [viewMode, setViewMode] = React.useState<ViewMode>("read");
  const [navOpen, setNavOpen] = React.useState(true);
  const [tocOpen, setTocOpen] = React.useState(true);
  const textareaRef = React.useRef<TextAreaRef>(null);

  // --- Editor local state (synced when active memo changes) --------------
  const [editTitle, setEditTitle] = React.useState("");
  const [editContent, setEditContent] = React.useState("");
  const [editCategory, setEditCategory] = React.useState("");
  const [dirty, setDirty] = React.useState(false);

  // --- New memo modal state ----------------------------------------------
  const [createOpen, setCreateOpen] = React.useState(false);
  const [createForm, setCreateForm] = React.useState({
    title: "",
    content: "",
    category: "",
  });

  // --- Queries ------------------------------------------------------------
  const { data: categories = [] } = useQuery({
    queryKey: ["memo-categories"],
    queryFn: memos.categories,
    staleTime: 10_000,
  });

  // Unfiltered list drives category counts + selection so searching never
  // zeroes the counts or drops the currently open memo.
  const { data: allMemos = [] } = useQuery({
    queryKey: ["memos", "all"],
    queryFn: () => memos.list(),
  });
  const { data: searchedMemos, isLoading } = useQuery({
    queryKey: ["memos", { q: searchQ }],
    queryFn: () => memos.list({ q: searchQ }),
    enabled: searchQ.trim().length > 0,
  });
  const listSource = searchQ.trim() ? searchedMemos || [] : allMemos;

  // Filter memos by selected category on the client (the backend supports
  // it too, but we want the sidebar counts to stay stable when switching).
  const filteredMemos = React.useMemo(() => {
    if (activeCategory === ALL_CATEGORY) return listSource;
    if (activeCategory === UNCATEGORIZED)
      return listSource.filter((m) => !m.category);
    return listSource.filter((m) => m.category === activeCategory);
  }, [listSource, activeCategory]);

  const activeMemo = React.useMemo(
    () => allMemos.find((m) => m.id === activeMemoId) || null,
    [allMemos, activeMemoId],
  );

  // Auto-select first memo only when nothing is selected; never clear the
  // selection because a search/category filter came back empty.
  React.useEffect(() => {
    if (activeMemoId === null && filteredMemos.length > 0) {
      setActiveMemoId(filteredMemos[0].id);
    }
  }, [filteredMemos, activeMemoId]);

  // Sync editor fields when switching memo.
  React.useEffect(() => {
    if (activeMemo) {
      setEditTitle(activeMemo.title);
      setEditContent(activeMemo.content || "");
      setEditCategory(activeMemo.category || "");
      setDirty(false);
    }
  }, [activeMemo?.id]); // eslint-disable-line react-hooks/exhaustive-deps

  // --- Mutations ----------------------------------------------------------
  const createMut = useMutation({
    mutationFn: () =>
      memos.create({
        title: createForm.title.trim(),
        content: createForm.content || null,
        category: createForm.category.trim() || null,
      }),
    onSuccess: (item) => {
      qc.invalidateQueries({ queryKey: ["memos"] });
      qc.invalidateQueries({ queryKey: ["memo-categories"] });
      setCreateOpen(false);
      setCreateForm({ title: "", content: "", category: "" });
      setActiveMemoId(item.id);
      setActiveCategory(
        item.category
          ? categories.includes(item.category)
            ? item.category
            : ALL_CATEGORY
          : activeCategory,
      );
      setViewMode("edit");
      message.success("备忘录已创建");
    },
    onError: (e) => message.error(extractError(e, "创建失败")),
  });

  const updateMut = useMutation({
    mutationFn: () => {
      if (!activeMemo) throw new Error("No active memo");
      return memos.update(activeMemo.id, {
        title: editTitle.trim(),
        content: editContent,
        category: editCategory.trim() || null,
      });
    },
    onSuccess: (item) => {
      qc.invalidateQueries({ queryKey: ["memos"] });
      qc.invalidateQueries({ queryKey: ["memo-categories"] });
      setDirty(false);
      // Update local state from server response
      setEditTitle(item.title);
      setEditContent(item.content || "");
      setEditCategory(item.category || "");
      message.success("已保存");
    },
    onError: (e) => message.error(extractError(e, "保存失败")),
  });

  const togglePinMut = useMutation({
    mutationFn: (memo: MemoItem) =>
      memos.update(memo.id, { pinned: !memo.pinned }),
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: ["memos"] });
    },
    onError: (e) => message.error(extractError(e, "操作失败")),
  });

  const deleteMut = useMutation({
    mutationFn: (id: number) => memos.remove(id),
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: ["memos"] });
      qc.invalidateQueries({ queryKey: ["memo-categories"] });
      message.info("备忘录已删除");
    },
    onError: (e) => message.error(extractError(e, "删除失败")),
  });

  // --- Handlers -----------------------------------------------------------
  const handleSave = () => {
    if (!activeMemo) return;
    if (!editTitle.trim()) {
      message.warning("标题不能为空");
      return;
    }
    updateMut.mutate();
  };

  const handleDelete = (memo: MemoItem) => {
    modal.confirm({
      title: `删除备忘录「${memo.title}」？`,
      content: "删除后不可恢复。",
      okText: "删除",
      okButtonProps: { danger: true },
      cancelText: "取消",
      onOk: () => deleteMut.mutate(memo.id),
    });
  };

  const handleSelectMemo = (memo: MemoItem) => {
    if (dirty && activeMemo) {
      modal.confirm({
        title: "当前编辑未保存",
        content: "切换后将丢失未保存的修改，确定继续？",
        okText: "放弃修改",
        cancelText: "取消",
        onOk: () => {
          setDirty(false);
          setActiveMemoId(memo.id);
        },
      });
      return;
    }
    setActiveMemoId(memo.id);
  };

  // --- Category counts ----------------------------------------------------
  const categoryCounts = React.useMemo(() => {
    const map: Record<string, number> = {};
    for (const m of allMemos) {
      const key = m.category || UNCATEGORIZED;
      map[key] = (map[key] || 0) + 1;
    }
    return map;
  }, [allMemos]);

  // --- Editor toolbar helpers (operate on textarea selection) ------------
  const applyEdit = (
    transform: (value: string, start: number, end: number) => {
      text: string;
      selStart: number;
      selEnd: number;
    },
  ) => {
    const ta = textareaRef.current?.resizableTextArea?.textArea;
    const start = ta?.selectionStart ?? editContent.length;
    const end = ta?.selectionEnd ?? editContent.length;
    const { text, selStart, selEnd } = transform(editContent, start, end);
    setEditContent(text);
    setDirty(true);
    requestAnimationFrame(() => {
      const el = textareaRef.current?.resizableTextArea?.textArea;
      el?.focus();
      el?.setSelectionRange(selStart, selEnd);
    });
  };
  const wrapSelection = (before: string, after: string, placeholder: string) =>
    applyEdit((value, start, end) => {
      const selected = value.slice(start, end) || placeholder;
      const text =
        value.slice(0, start) + before + selected + after + value.slice(end);
      return {
        text,
        selStart: start + before.length,
        selEnd: start + before.length + selected.length,
      };
    });
  const prefixLines = (prefix: string | ((i: number) => string)) =>
    applyEdit((value, start, end) => {
      const lineStart = value.lastIndexOf("\n", start - 1) + 1;
      const segment = value.slice(lineStart, end);
      const lines = segment.split("\n");
      const replaced = lines
        .map((line, i) =>
          (typeof prefix === "function" ? prefix(i) : prefix) + line,
        )
        .join("\n");
      const text = value.slice(0, lineStart) + replaced + value.slice(end);
      return { text, selStart: lineStart, selEnd: lineStart + replaced.length };
    });
  const insertBlock = (block: string) =>
    applyEdit((value, start, end) => {
      const needsLead = start > 0 && value[start - 1] !== "\n";
      const inserted = (needsLead ? "\n\n" : "") + block + "\n";
      const text = value.slice(0, start) + inserted + value.slice(end);
      const cursor = start + inserted.length;
      return { text, selStart: cursor, selEnd: cursor };
    });

  const editorTools: Array<{
    title: string;
    icon: React.ReactNode;
    onClick: () => void;
  }> = [
    { title: "加粗", icon: <BoldOutlined />, onClick: () => wrapSelection("**", "**", "加粗文本") },
    { title: "二级标题", icon: <span className="slf-memo-tool-text">H2</span>, onClick: () => prefixLines("## ") },
    { title: "三级标题", icon: <span className="slf-memo-tool-text">H3</span>, onClick: () => prefixLines("### ") },
    { title: "无序列表", icon: <UnorderedListOutlined />, onClick: () => prefixLines("- ") },
    { title: "有序列表", icon: <OrderedListOutlined />, onClick: () => prefixLines((i) => `${i + 1}. `) },
    { title: "任务清单", icon: <span className="slf-memo-tool-text">☑</span>, onClick: () => prefixLines("- [ ] ") },
    { title: "行内代码", icon: <CodeOutlined />, onClick: () => wrapSelection("`", "`", "code") },
    {
      title: "代码块",
      icon: <span className="slf-memo-tool-text">{"</>"}</span>,
      onClick: () => insertBlock("```bash\n# 在此输入代码\n```"),
    },
    { title: "链接", icon: <LinkOutlined />, onClick: () => wrapSelection("[", "](https://)", "链接文本") },
    {
      title: "表格",
      icon: <TableOutlined />,
      onClick: () =>
        insertBlock("| 列1 | 列2 |\n| --- | --- |\n| 内容 | 内容 |"),
    },
    { title: "引用", icon: <span className="slf-memo-tool-text">❝</span>, onClick: () => prefixLines("> ") },
  ];

  const headings = React.useMemo(
    () => extractHeadings(editContent),
    [editContent],
  );

  // --- Render: left sidebar (categories) ----------------------------------
  const renderSidebar = () => (
    <aside className="slf-memo-sidebar">
      <div className="slf-memo-sidebar-header">
        <span className="slf-memo-sidebar-title">
          <FolderOpenOutlined /> 分类导航
        </span>
        <Button
          type="primary"
          size="small"
          icon={<PlusOutlined />}
          onClick={() => setCreateOpen(true)}
        >
          新建
        </Button>
      </div>
      <div className="slf-memo-sidebar-search">
        <Input
          allowClear
          size="small"
          placeholder="搜索标题或内容..."
          prefix={<SearchOutlined />}
          value={searchQ}
          onChange={(e) => setSearchQ(e.target.value)}
        />
      </div>
      <nav className="slf-memo-cat-list">
        <button
          className={`slf-memo-cat-item ${
            activeCategory === ALL_CATEGORY ? "is-active" : ""
          }`}
          onClick={() => setActiveCategory(ALL_CATEGORY)}
        >
          <span className="slf-memo-cat-label">
            <FileTextOutlined /> 全部备忘
          </span>
          <span className="slf-memo-cat-count">{allMemos.length}</span>
        </button>
        {categories.map((cat) => (
          <button
            key={cat}
            className={`slf-memo-cat-item ${
              activeCategory === cat ? "is-active" : ""
            }`}
            onClick={() => setActiveCategory(cat)}
          >
            <span className="slf-memo-cat-label">
              <FolderOpenOutlined /> {cat}
            </span>
            <span className="slf-memo-cat-count">
              {categoryCounts[cat] || 0}
            </span>
          </button>
        ))}
        {allMemos.some((m) => !m.category) && (
          <button
            className={`slf-memo-cat-item ${
              activeCategory === UNCATEGORIZED ? "is-active" : ""
            }`}
            onClick={() => setActiveCategory(UNCATEGORIZED)}
          >
            <span className="slf-memo-cat-label">
              <FileTextOutlined /> 未分类
            </span>
            <span className="slf-memo-cat-count">
              {categoryCounts[UNCATEGORIZED] || 0}
            </span>
          </button>
        )}
      </nav>
    </aside>
  );

  // --- Render: middle list ------------------------------------------------
  const renderList = () => (
    <div className="slf-memo-list">
      <div className="slf-memo-list-header">
        <Typography.Text strong>
          {activeCategory === ALL_CATEGORY
            ? "全部备忘录"
            : activeCategory === UNCATEGORIZED
              ? "未分类"
              : activeCategory}
        </Typography.Text>
        <span className="slf-memo-list-count">{filteredMemos.length} 条</span>
      </div>
      <div className="slf-memo-list-body">
        {isLoading ? (
          <div style={{ padding: 16 }}>
            <Skeleton active paragraph={{ rows: 3 }} />
          </div>
        ) : filteredMemos.length === 0 ? (
          <Empty
            image={Empty.PRESENTED_IMAGE_SIMPLE}
            description={searchQ.trim() ? "没有匹配的备忘录" : "暂无备忘录"}
            style={{ marginTop: 40 }}
          >
            {searchQ.trim() ? (
              <Button size="small" onClick={() => setSearchQ("")}>
                清除搜索
              </Button>
            ) : (
              <Button
                size="small"
                type="primary"
                icon={<PlusOutlined />}
                onClick={() => setCreateOpen(true)}
              >
                新建备忘录
              </Button>
            )}
          </Empty>
        ) : (
          filteredMemos.map((memo) => {
            const isActive = memo.id === activeMemoId;
            return (
              <div
                key={memo.id}
                className={`slf-memo-card ${isActive ? "is-active" : ""}`}
                onClick={() => handleSelectMemo(memo)}
              >
                <div className="slf-memo-card-head">
                  {memo.pinned && (
                    <PushpinFilled className="slf-memo-card-pin" />
                  )}
                  <span className="slf-memo-card-title">{memo.title}</span>
                </div>
                {memo.content && (
                  <div className="slf-memo-card-excerpt">
                    {memoExcerpt(memo.content)}
                  </div>
                )}
                <div className="slf-memo-card-meta">
                  {memo.category && (
                    <Tag className="slf-memo-card-tag">{memo.category}</Tag>
                  )}
                  <span className="slf-memo-card-time">
                    {fromNow(memo.updated_at)}
                  </span>
                </div>
              </div>
            );
          })
        )}
      </div>
    </div>
  );

  // --- Render: right editor/preview ---------------------------------------
  const renderEditor = () => {
    if (!activeMemo) {
      return (
        <div className="slf-memo-editor-empty">
          <Empty
            image={<ReadOutlined style={{ fontSize: 48, color: "rgba(125,125,140,0.35)" }} />}
            description="选择一条备忘录开始阅读或编辑"
          />
        </div>
      );
    }

    return (
      <div className="slf-memo-editor">
        {/* Toolbar */}
        <div className="slf-memo-editor-toolbar">
          <div className="slf-memo-editor-toolbar-left">
            <Button
              size="small"
              type={navOpen ? "primary" : "text"}
              icon={<MenuOutlined />}
              onClick={() => setNavOpen((v) => !v)}
            >
              笔记列表
            </Button>
            <Segmented
              size="small"
              value={viewMode}
              onChange={(v) => setViewMode(v as ViewMode)}
              options={[
                { label: "阅读", value: "read", icon: <EyeOutlined /> },
                { label: "双栏", value: "split", icon: <ReadOutlined /> },
                { label: "编辑", value: "edit", icon: <EditOutlined /> },
              ]}
            />
          </div>
          <div className="slf-memo-editor-toolbar-right">
            <Tooltip title={activeMemo.pinned ? "取消置顶" : "置顶"}>
              <Button
                size="small"
                type="text"
                icon={
                  activeMemo.pinned ? <PushpinFilled /> : <PushpinOutlined />
                }
                onClick={() => togglePinMut.mutate(activeMemo)}
                style={
                  activeMemo.pinned
                    ? { color: "var(--accent)" }
                    : undefined
                }
              />
            </Tooltip>
            <span className="slf-memo-toolbar-divider" />
            <Tooltip title="删除">
              <Button
                size="small"
                type="text"
                danger
                icon={<DeleteOutlined />}
                onClick={() => handleDelete(activeMemo)}
              />
            </Tooltip>
            {viewMode !== "read" && (
              <Button
                size="small"
                type="primary"
                loading={updateMut.isPending}
                disabled={!dirty}
                onClick={handleSave}
              >
                保存
              </Button>
            )}
          </div>
        </div>

        {/* Title + category row */}
        <div className="slf-memo-editor-meta">
          <Input
            value={editTitle}
            onChange={(e) => {
              setEditTitle(e.target.value);
              setDirty(true);
            }}
            placeholder="备忘录标题"
            className="slf-memo-editor-title"
            size="large"
            variant="borderless"
          />
          <AutoComplete
            value={editCategory}
            onChange={(v) => {
              setEditCategory(v);
              setDirty(true);
            }}
            options={categories.map((c) => ({ value: c }))}
            placeholder="分类（可选）"
            className="slf-memo-editor-category"
            style={{ width: 180 }}
            allowClear
            filterOption={(input, option) =>
              (option?.value || "").toLowerCase().includes(input.toLowerCase())
            }
          />
        </div>

        {/* Content area */}
        <div className="slf-memo-editor-body">
          {/* Editor pane */}
          {(viewMode === "edit" || viewMode === "split") && (
            <div
              className="slf-memo-editor-pane"
              style={{ flex: viewMode === "split" ? "1 1 50%" : "1 1 100%" }}
            >
              <div className="slf-memo-md-toolbar">
                {editorTools.map((tool) => (
                  <Tooltip key={tool.title} title={tool.title}>
                    <Button
                      size="small"
                      type="text"
                      icon={tool.icon}
                      onMouseDown={(e) => e.preventDefault()}
                      onClick={tool.onClick}
                    />
                  </Tooltip>
                ))}
              </div>
              <Input.TextArea
                ref={textareaRef}
                value={editContent}
                onChange={(e) => {
                  setEditContent(e.target.value);
                  setDirty(true);
                }}
                placeholder="在此输入 Markdown 内容..."
                autoSize={{ minRows: 20 }}
                className="slf-memo-editor-textarea"
                spellCheck={false}
              />
            </div>
          )}

          {/* Preview pane */}
          {(viewMode === "read" || viewMode === "split") && (
            <div
              className={`slf-memo-editor-pane slf-memo-preview${viewMode === "read" ? " is-read" : ""}`}
              style={{ flex: viewMode === "split" ? "1 1 50%" : "1 1 100%" }}
            >
              <div className="slf-memo-preview-inner">
                {headings.length >= 2 && (
                  <div className="slf-memo-toc">
                    <button
                      type="button"
                      className="slf-memo-toc-toggle"
                      onClick={() => setTocOpen((v) => !v)}
                    >
                      目录 {tocOpen ? "▾" : "▸"}
                    </button>
                    {tocOpen && (
                      <nav className="slf-memo-toc-list">
                        {headings.map((h) => (
                          <a
                            key={h.id}
                            href={`#${h.id}`}
                            className="slf-memo-toc-item"
                            style={{ paddingLeft: 8 + (h.level - 1) * 14 }}
                            onClick={(e) => {
                              e.preventDefault();
                              document
                                .getElementById(h.id)
                                ?.scrollIntoView({ behavior: "smooth", block: "start" });
                            }}
                          >
                            {h.text}
                          </a>
                        ))}
                      </nav>
                    )}
                  </div>
                )}
                <MarkdownView markdown={editContent} />
              </div>
            </div>
          )}
        </div>

        {/* Footer */}
        <div className="slf-memo-editor-footer">
          <span>{editContent.length} 字符</span>
          <span>更新于 {fromNow(activeMemo.updated_at)}</span>
          {dirty && <span className="slf-memo-dirty">● 未保存</span>}
        </div>
      </div>
    );
  };

  // --- Render: create modal ----------------------------------------------
  const renderCreateModal = () => (
    <Modal
      title={
        <span>
          <PlusOutlined style={{ color: "var(--accent)" }} /> 新建备忘录
        </span>
      }
      open={createOpen}
      onCancel={() => setCreateOpen(false)}
      onOk={() => {
        if (!createForm.title.trim()) {
          message.warning("请输入标题");
          return;
        }
        createMut.mutate();
      }}
      confirmLoading={createMut.isPending}
      okText="创建"
      cancelText="取消"
      destroyOnHidden
    >
      <div style={{ display: "flex", flexDirection: "column", gap: 12, marginTop: 8 }}>
        <Input
          placeholder="标题"
          value={createForm.title}
          onChange={(e) =>
            setCreateForm((f) => ({ ...f, title: e.target.value }))
          }
          autoFocus
          onPressEnter={() => {
            if (createForm.title.trim()) createMut.mutate();
          }}
        />
        <AutoComplete
          placeholder="分类（可选，可选已有或输入新分类）"
          value={createForm.category}
          onChange={(v) => setCreateForm((f) => ({ ...f, category: v }))}
          options={categories.map((c) => ({ value: c }))}
          allowClear
          filterOption={(input, option) =>
            (option?.value || "").toLowerCase().includes(input.toLowerCase())
          }
        />
        <Input.TextArea
          placeholder="正文内容（Markdown 格式，可留空稍后编辑）"
          value={createForm.content}
          onChange={(e) =>
            setCreateForm((f) => ({ ...f, content: e.target.value }))
          }
          rows={6}
          style={{
            fontFamily:
              '"JetBrains Mono", ui-monospace, SFMono-Regular, Menlo, Consolas, monospace',
            fontFeatureSettings: '"liga" 1, "calt" 1',
          }}
        />
      </div>
    </Modal>
  );

  return (
    <div className={`slf-memo-page${viewMode === "read" ? " is-reading" : ""}`}>
      {navOpen && renderSidebar()}
      {navOpen && renderList()}
      {renderEditor()}
      {renderCreateModal()}
    </div>
  );
}
