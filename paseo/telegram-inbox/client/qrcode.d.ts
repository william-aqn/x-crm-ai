declare function qrcode(version:0, level:"M"): {
  addData(data:string):void;
  make():void;
  isDark(row:number, column:number):boolean;
  getModuleCount():number;
};
export = qrcode;
