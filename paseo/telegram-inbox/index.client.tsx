import type {PluginClientContext,PluginScreenProps,PluginSidebarItemProps} from "@getpaseo/plugin/client";
import {SidebarRow} from "@getpaseo/plugin/client/ui";
import {Main,titles,type Tab} from "./client/main";
import {messages} from "./client/i18n";
import {OrderFiles} from "./client/workspace";
import {ClientsRow} from "./client/unread";
import {DialogsRow} from "./client/shortcuts";
import {ImportReview,ImportReviewControl,ImportReviewScreen} from "./client/product-import";
import {importItem} from "./shared/product-import";
import {AudioMaterialsControl,InviteSuggestion} from "./client/invitations";
import {invitationTarget} from "./shared/invitations";

export default function contribute(client:PluginClientContext) {
  client.addTimelineRenderer({kind:"sms-invitation",version:1,schema:invitationTarget,Component:InviteSuggestion});
  client.addComposerItem({id:"audio-materials",Component:AudioMaterialsControl});
  client.addTimelineRenderer({kind:"product-import-review",version:1,schema:importItem,Component:ImportReview});
  client.addScreen({id:"product-import-review",title:messages.message("products.chooseProducts"),Component:ImportReviewScreen});
  client.addComposerItem({id:"product-import-review",Component:({host})=><ImportReviewControl hostId={host.id}
    open={job=>client.openScreen({screenId:"product-import-review",params:job})}/>});
  function screen(id:Tab) {
    const Component=(props:PluginScreenProps)=><Main {...props} initial={id} openScreen={route=>client.openScreen(route)}/>;
    client.addScreen({id,title:messages.message(titles[id]),Component});
  }
  function sidebar(id:"today"|"products", icon:string) {
    const Component=({currentScreen,openScreen}:PluginSidebarItemProps)=><SidebarRow icon={icon}
      active={currentScreen?.screenId===id} onPress={()=>openScreen({screenId:id,params:{opened:String(Date.now())}})}/>;
    client.addSidebarHeaderItem({id,title:messages.message(titles[id]),Component});
  }
  screen("dialogs");
  screen("conversation");
  screen("today");
  screen("clients");
  screen("products");
  screen("stations");
  sidebar("today","CalendarDays");
  client.addSidebarHeaderItem({id:"dialogs",title:messages.message(titles.dialogs),Component:DialogsRow});
  client.addSidebarHeaderItem({id:"clients",title:messages.message(titles.clients),Component:ClientsRow});
  sidebar("products","Package");
  client.addWorkspacePanel({id:"order-files",title:messages.message("nav.orderFiles"),icon:"Files",Component:OrderFiles});
  return ()=>{};
}
