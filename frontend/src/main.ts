import { createApp } from "vue";
import {
  ElAlert, ElButton, ElCheckbox, ElConfigProvider, ElDialog, ElInput, ElLoading, ElMenu,
  ElMenuItem, ElOption, ElPagination, ElProgress, ElSelect, ElTable, ElTableColumn, ElTag
} from "element-plus";
import "element-plus/dist/index.css";
import "./style/reset.scss";
import "./bond/bond.css";
import App from "./App.vue";
import router from "./bond/router";

const app = createApp(App).use(router);
for (const component of [
  ElAlert, ElButton, ElCheckbox, ElConfigProvider, ElDialog, ElInput, ElMenu, ElMenuItem,
  ElOption, ElPagination, ElProgress, ElSelect, ElTable, ElTableColumn, ElTag
]) app.component(component.name!, component);
app.directive("loading", ElLoading.directive);
app.mount("#app");
