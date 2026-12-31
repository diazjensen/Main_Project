const form = document.querySelector("#new-todo");
const list = document.querySelector("#todos");
const error = document.querySelector("#error");
const counter = document.querySelector("#counter");
const filter = new URLSearchParams(location.search).get("filter");

let todos = [];

async function send(method, path, body) {
  const response = await fetch(path, { method, body: body && JSON.stringify(body) });
  const data = await response.json();
  error.textContent = response.ok ? "" : data.error;
  return response.ok ? data : null;
}

async function load() {
  todos = (await send("GET", "/api/todos")) ?? [];
  render();
}

function isShown(todo) {
  if (filter === "active") return !todo.done;
  if (filter === "completed") return todo.done;
  return true;
}

function render() {
  list.replaceChildren(...todos.filter(isShown).map(renderTodo));
  const left = todos.filter((todo) => !todo.done).length;
  counter.textContent = `${left} left`;
}

function renderTodo(todo) {
  const item = document.createElement("li");
  item.classList.toggle("done", todo.done);

  const label = document.createElement("label");
  const box = document.createElement("input");
  box.type = "checkbox";
  box.checked = todo.done;
  box.addEventListener("change", async () => {
    await send("PATCH", `/api/todos/${todo.id}`, { done: box.checked });
    await load();
  });
  label.append(box, ` ${todo.title}`);

  const priority = document.createElement("span");
  priority.textContent = todo.priority;

  const remove = document.createElement("button");
  remove.type = "button";
  remove.textContent = "Delete";
  remove.setAttribute("aria-label", `Delete ${todo.title}`);
  remove.addEventListener("click", async () => {
    if (await send("DELETE", `/api/todos/${todo.id}`)) {
      todos = todos.filter((other) => other.id !== todo.id);
      render();
    }
  });

  item.append(label, priority, remove);
  return item;
}

form.addEventListener("submit", async (event) => {
  event.preventDefault();
  const { title, priority } = form.elements;
  if (await send("POST", "/api/todos", { title: title.value, priority: priority.value })) {
    form.reset();
    await load();
  }
});

load();
