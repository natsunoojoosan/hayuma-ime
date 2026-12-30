// はゆま R-203: shunti エンジン（MIT）を、別のプロセスとして動かす小さな変換サーバー。
// 標準入力から1行 "id\t文脈\t読み\n"（UTF-8）、標準出力へ1行 "id\tマイクロ秒\t候補1|候補2|…\n"。通信（ネットワーク）はしない。
// 標準入力が閉じたら（脳が終わったら）終了する。使い方: shunti_server lex model
#include "engine.h"
#include <windows.h>
#include <io.h>
#include <fcntl.h>
#include <cstdio>
#include <string>
#include <vector>
#include <chrono>
static std::u16string u8to16(const std::string& s){int n=MultiByteToWideChar(CP_UTF8,0,s.data(),(int)s.size(),0,0);std::u16string r(n,0);if(n)MultiByteToWideChar(CP_UTF8,0,s.data(),(int)s.size(),(wchar_t*)&r[0],n);return r;}
static std::string u16to8(const char16_t* p,int n){if(!n)return"";int m=WideCharToMultiByte(CP_UTF8,0,(const wchar_t*)p,n,0,0,0,0);std::string r(m,0);WideCharToMultiByte(CP_UTF8,0,(const wchar_t*)p,n,&r[0],m,0,0);return r;}
int main(int argc,char**argv){
  if(argc<3)return 2;
  _setmode(_fileno(stdin),_O_BINARY);_setmode(_fileno(stdout),_O_BINARY);
  kkc_engine*e=kkc_open_files(argv[1],argv[2]);
  if(!e){fputs("FAIL\n",stdout);fflush(stdout);return 1;}
  kkc_set_threads(e,1);
  kkc_set_typo(e,0,0.0f);kkc_set_latin(e,0);kkc_set_latin_mid2(e,0);kkc_set_suggest(e,0);   // 打ち間違いの直し・英字の語は使わない
  fputs("READY\n",stdout);fflush(stdout);
  std::vector<char> buf(1<<16);std::vector<char16_t> o(1<<14);
  std::string line;
  for(;;){
    line.clear();int c;
    while((c=fgetc(stdin))!=EOF&&c!='\n')line.push_back((char)c);
    if(c==EOF&&line.empty())break;
    while(!line.empty()&&line.back()=='\r')line.pop_back();
    size_t t1=line.find('\t');size_t t2=t1==std::string::npos?t1:line.find('\t',t1+1);
    if(t2==std::string::npos){fputs("0\t0\t\n",stdout);fflush(stdout);if(c==EOF)break;continue;}
    std::string id=line.substr(0,t1);
    std::u16string ctx=u8to16(line.substr(t1+1,t2-t1-1)),kana=u8to16(line.substr(t2+1));
    if(ctx.size()>120)ctx=ctx.substr(ctx.size()-120);
    auto a=std::chrono::steady_clock::now();
    int n=kana.empty()?0:kkc_convert(e,(const uint16_t*)ctx.data(),(int)ctx.size(),(const uint16_t*)kana.data(),(int)kana.size(),3,1,(uint16_t*)o.data(),(int)o.size());
    double us=std::chrono::duration<double,std::micro>(std::chrono::steady_clock::now()-a).count();
    std::string cands;size_t p=0;for(int k=0;k<n&&p<o.size();k++){size_t q=p;while(q<o.size()&&o[q])q++;cands+=u16to8(&o[p],(int)(q-p));cands+="|";p=q+1;}
    printf("%s\t%.0f\t%s\n",id.c_str(),us,cands.c_str());fflush(stdout);
    if(c==EOF)break;
  }
  kkc_close(e);return 0;}
