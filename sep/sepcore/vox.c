// parity voxelizer: vox in.stl ox oy oz h nx ny nz out.raw  (binary STL)
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <math.h>
typedef struct {int n,cap; float *z;} Col;
static int cmpf(const void*a,const void*b){float x=*(float*)a,y=*(float*)b;return (x>y)-(x<y);}
int main(int argc,char**argv){
  FILE*f=fopen(argv[1],"rb"); double ox=atof(argv[2]),oy=atof(argv[3]),oz=atof(argv[4]),h=atof(argv[5]);
  int nx=atoi(argv[6]),ny=atoi(argv[7]),nz=atoi(argv[8]);
  char hdr[80]; fread(hdr,1,80,f); unsigned int nt; fread(&nt,4,1,f);
  Col*cols=calloc((size_t)nx*ny,sizeof(Col));
  for(unsigned t=0;t<nt;t++){
    float b[12]; unsigned short a; fread(b,4,12,f); fread(&a,2,1,f);
    double X[3],Y[3],Z[3]; for(int k=0;k<3;k++){X[k]=b[3+3*k];Y[k]=b[4+3*k];Z[k]=b[5+3*k];}
    double minx=fmin(X[0],fmin(X[1],X[2])),maxx=fmax(X[0],fmax(X[1],X[2]));
    double miny=fmin(Y[0],fmin(Y[1],Y[2])),maxy=fmax(Y[0],fmax(Y[1],Y[2]));
    int i0=(int)ceil((minx-ox)/h-0.5),i1=(int)floor((maxx-ox)/h-0.5);
    int j0=(int)ceil((miny-oy)/h-0.5),j1=(int)floor((maxy-oy)/h-0.5);
    if(i0<0)i0=0; if(j0<0)j0=0; if(i1>=nx)i1=nx-1; if(j1>=ny)j1=ny-1;
    double d=(X[1]-X[0])*(Y[2]-Y[0])-(X[2]-X[0])*(Y[1]-Y[0]); if(fabs(d)<1e-14) continue;
    for(int i=i0;i<=i1;i++) for(int j=j0;j<=j1;j++){
      double px=ox+(i+0.5)*h+1e-7, py=oy+(j+0.5)*h+1.3e-7;
      double l1=((X[1]-px)*(Y[2]-py)-(X[2]-px)*(Y[1]-py))/d;
      double l2=((X[2]-px)*(Y[0]-py)-(X[0]-px)*(Y[2]-py))/d;
      double l3=1-l1-l2;
      if(l1<0||l2<0||l3<0) continue;
      float z=(float)(l1*Z[0]+l2*Z[1]+l3*Z[2]);
      Col*c=&cols[(size_t)i*ny+j]; if(c->n==c->cap){c->cap=c->cap?c->cap*2:8;c->z=realloc(c->z,c->cap*4);} c->z[c->n++]=z;
    }
  }
  unsigned char*out=calloc((size_t)nx*ny*nz,1);
  for(size_t c=0;c<(size_t)nx*ny;c++){ Col*C=&cols[c]; if(C->n<2) continue; qsort(C->z,C->n,4,cmpf);
    for(int p=0;p+1<C->n;p+=2){ int k0=(int)ceil((C->z[p]-oz)/h-0.5), k1=(int)floor((C->z[p+1]-oz)/h-0.5);
      if(k0<0)k0=0; if(k1>=nz)k1=nz-1; for(int k=k0;k<=k1;k++) out[c*nz+k]=1; } }
  FILE*o=fopen(argv[9],"wb"); fwrite(out,1,(size_t)nx*ny*nz,o); fclose(o); return 0;}
