const lookup = document.querySelector("#class-lookup");
const quotas = document.querySelector("#room-quotas");
const insert = document.querySelector("#insert-class");
if (lookup && quotas && insert) {
    insert.hidden = false;
    insert.addEventListener("click", () => {
        const selected = lookup.value.trim().match(/^([0-9]+)(?:\s+·.*)?$/);
        if (!selected) {
            lookup.setCustomValidity("请选择一个班级或填写班级编号。");
            lookup.reportValidity();
            return;
        }
        quotas.value = [quotas.value.trim(), `${selected[1]}:`].filter(Boolean).join(" ");
        quotas.focus();
        quotas.setSelectionRange(quotas.value.length, quotas.value.length);
    });
    lookup.addEventListener("input", () => lookup.setCustomValidity(""));
}
