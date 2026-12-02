***********************************************************
* PROGRAM RUNJOB
* Purpose: Create run commands and execute LS-DYNA MPP
*          simulation.
* Author: Drew Malechuk
* Date: 6 May 2024
*
* v1.01: Added capability to run from /data drive
* v1.02: Added MPP version 10.0.0 to run options
* v1.03: Added MPP version 10.1.0 to run options
* v1.04: Added MPP version 11.0.0 to run options
*        Added MPP version 9.1.1 to run options
* v1.05: Added MPP version 10.2.0 to run options
* v1.06: Added MPP version 9.2.0_umat to run options
* v1.07: Added MPP version 11.1.0 to run options
* v1.08: Added MPP version 9.2.0 to run options
* v1.10: Added Nodes 240 and 241 as run options
* v1.11: Added restart option and -intra=mix option
*        Added MPP version 9.3.0 to run option
* v2.00: Modified for use on PARADOX
* v2.01: Added stop if requested node is already in use
*        Added MPP version 10.1.0s sharelib to run options
* v2.02  Added MPP version 11.1.0s sharelib to run options
* v2.03  Added MPP version 12.0.0s to run options
*        Added MPP version 12.0.0_umat to run options
* v2.04  Added text ID option to version 12.0.0
*        Added MPP version 11.2.2 to run options
* v2.05  Removed DEBUG option as no longer needed 
*        for PARADOX
*        Added execution of kill_by_pid after every run
*        Added version 13.0.0 to run options
* v2.06  Added MPP version 12.1.0s to run options
*        Added MPP version 12.1.0d to run options
* v2.07  Added MPP version 14.0.0s to run options
*        Added MPP version 13.1.0s to run options
*        Added MPP version 14.0.0d to run options
*        Added MPP version 13.1.1s to run options
*        Added MPP version 13.1.1d to run options
*        Added MPP version 11.1.0du to run options
*        Added MPP version 12.0.0du to run options
*        Added MPP version 11.2.2du to run options
*        Added MPP version 14.0.0su to run options
*        Added MPP version 14.0.0du to run options
*        Added MPP version 13.1.1su to run options
*        Added MPP version 13.1.1du to run options
*        Added MPP version 14.0.0su to run options
*        Added MPP version 14.1.0s to run options
*        Added MPP version 14.1.0d to run options
* v2.08  Added MPP version 15.0.2s to run options
*        Added MPP version 15.0.2d to run options
*        Added MPP version 14.2.0s to run options
*        Added MPP version 14.2.0d to run options
*        Added MPP version 16.1.0s to run options
*        Added MPP version 16.1.0d to run options
*
***********************************************************

      program runjob

      implicit none

      character*500 path

      integer nodes(16)
      integer version
      integer infmak
      integer memory
      integer cleand
      integer restart

      call input(nodes,version,infmak,memory,cleand,restart)
      if(restart.eq.0)then
         call clean(cleand)
      end if
      call check_use(nodes)
      call getpath(path)
      call appfile(nodes,version,infmak,memory,path,restart)
      call run()
      call clean_license()

      end program

***********************************************************
      subroutine input(nodes,version,infmak,memory,cleand,restart)
     &                 

      implicit none

      character*100 nodel
      character*100 keyword
      character*100 command
      character*100 ver
      character*100 text
      character*100 infmakny
      character*100 cleandny
      character*100 restartny

      integer nodes(16)
      integer version
      integer eof
      integer numprocs
      integer infmak
      integer memory
      integer cleand
      integer restart
      integer i
      logical fcheck

      command='clear'

      call system(command)

c Check to see if runjob.cfg file exists

      inquire(file='runjob.cfg',exist=fcheck)

      if(fcheck)then
      else
         write(*,*)
         write(*,'(A34)')'runjob.cfg File Missing, Stopping!'
         write(*,*)
         stop
      end if

c Read runjob.cfg input file

      open(unit=12,file='runjob.cfg',status='old')

      read(12,*,iostat=eof)keyword

      do while(eof.eq.0)

         if(keyword.eq.'nodes:')then
            backspace(12)
            read(12,'(A100)')nodel
         end if

         if(keyword.eq.'version:')then
            backspace(12)
            read(12,'(A100)')ver
         end if

         if(keyword.eq.'infmak:')then
            backspace(12)
            read(12,'(A7)',advance='no')text
            read(12,*)infmakny
         end if

         if(keyword.eq.'cleand:')then
            backspace(12)
            read(12,'(A7)',advance='no')text
            read(12,*)cleandny
         end if

         if(keyword.eq.'restart:')then
            backspace(12)
            read(12,'(A8)',advance='no')text
            read(12,*)restartny
         end if
   
         if(keyword.eq.'memory:')then
            backspace(12)
            read(12,'(A7)',advance='no')text
            read(12,*)memory
         end if

      read(12,*,iostat=eof)keyword

      end do

      close(12)

c Determine Requested Nodes

      nodes=0

      if(index(nodel,' 5 ').gt.0)nodes(5)=1
      if(index(nodel,' 6 ').gt.0)nodes(6)=1
      if(index(nodel,' 7 ').gt.0)nodes(7)=1
      if(index(nodel,' 8 ').gt.0)nodes(8)=1
      if(index(nodel,' 9 ').gt.0)nodes(9)=1
      if(index(nodel,'10').gt.0)nodes(10)=1
      if(index(nodel,'11').gt.0)nodes(11)=1
      if(index(nodel,'12').gt.0)nodes(12)=1

c Ensure that atleast 1 node was requested

      numprocs=0

      do i=5,12
         if(nodes(i).eq.1)numprocs=numprocs+1
      end do

      if(numprocs.eq.0)then
         write(*,*)
         write(*,'(A28)')'0 Nodes Requested, Stopping!'
         write(*,*)
         stop
      end if

c Determine Requested version of MPP LS-DYNA

      version=0

      if(index(ver,'1010s').gt.0)version=1
      if(index(ver,'1010d').gt.0)version=2
      if(index(ver,'1100s').gt.0)version=3
      if(index(ver,'1100d').gt.0)version=4
      if(index(ver,'1110s').gt.0)version=5
      if(index(ver,'1110d').gt.0)version=6
      if(index(ver,'910s').gt.0)version=7
      if(index(ver,'910d').gt.0)version=8
      if(index(ver,'1020s').gt.0)version=9
      if(index(ver,'1020d').gt.0)version=10
      if(index(ver,'1010su').gt.0)version=11
      if(index(ver,'1110su').gt.0)version=12
      if(index(ver,'1200s').gt.0)version=13
      if(index(ver,'1200su').gt.0)version=14
      if(index(ver,'1122s').gt.0)version=15
      if(index(ver,'1300s').gt.0)version=16
      if(index(ver,'1210s').gt.0)version=17
      if(index(ver,'1210d').gt.0)version=18
      if(index(ver,'1400s').gt.0)version=19
      if(index(ver,'1310s').gt.0)version=20
      if(index(ver,'1400d').gt.0)version=21
      if(index(ver,'1122d').gt.0)version=22
      if(index(ver,'1311s').gt.0)version=23
      if(index(ver,'1311d').gt.0)version=24
      if(index(ver,'1110du').gt.0)version=25
      if(index(ver,'1200du').gt.0)version=26
      if(index(ver,'1122du').gt.0)version=27
      if(index(ver,'1400du').gt.0)version=28
      if(index(ver,'1311du').gt.0)version=29
      if(index(ver,'1311su').gt.0)version=30
      if(index(ver,'1400su').gt.0)version=31
      if(index(ver,'1410s').gt.0)version=32
      if(index(ver,'1502s').gt.0)version=33
      if(index(ver,'1410d').gt.0)version=34
      if(index(ver,'1502d').gt.0)version=35
      if(index(ver,'1420s').gt.0)version=36
      if(index(ver,'1420d').gt.0)version=37
      if(index(ver,'1610s').gt.0)version=38
      if(index(ver,'1610d').gt.0)version=39


c Ensure a proper version of LS-DYNA has been selected

      if(version.eq.0)then
         write(*,*)
         write(*,'(A32)',advance='no')'MPP LS-DYNA Version Not Properly'
         write(*,'(A20)')' Selected, Stopping!'
         write(*,*)
         stop
      end if

c Assign infmak variable based on input file

      infmak=0

      if(index(infmakny,'Y').gt.0.or.index(infmakny,'y').gt.0)then
         infmak=1
      end if

c Assign cleand variable based on input file

      cleand=0

      if(index(cleandny,'Y').gt.0.or.index(cleandny,'y').gt.0)then
         cleand=1
      end if

c Assign restart variable based on input file

      restart=0

      if(index(restartny,'Y').gt.0.or.index(restartny,'y').gt.0)then
         restart=1
      end if

      end subroutine
***********************************************************
      subroutine clean(cleand)

      implicit none

      character*500 command
   
      integer cleand

      if(cleand.eq.1)then

         command='rm -rf part_des adptmp disk8* d3plot* dbout* scr* '
     &         //'runrsf* mes0* binout* d3ful* glst* '
     &         //'d3dump* d3hsp* runfu* alevfrc.* bg_* status* '
     &         //'matsum rbdout elout d3forc dbfsi d3iff* ndout '
     &         //'lspost.cfile lspost.msg kill_by* dyna.lsda* '
     &         //'mppt* switch.rd spooles.* messag d3drlf* d3eigv* '
     &         //' ./EROSION'

         call system(command)

      end if


      end subroutine
***********************************************************
      subroutine check_use(nodes)

      implicit none

      character*100 command
      character*100 text
      character*100 nodet
      character*100 timet
      integer nodes(16)
      integer dr
      integer eof
      integer i
      integer j

      dr=1

      do while(dr.eq.1)

      dr=0

      do i=5,12
         if(nodes(i).eq.1)then
            write(nodet,*)i
            if(i.lt.10)then
               command='ssh n00'//trim(adjustl(nodet))//' ps -A > '//
     &                 'jobs.dat'
            else
               command='ssh n0'//trim(adjustl(nodet))//' ps -A > '//
     &                 'jobs.dat'
            end if
            call system(command)

            open(unit=12,file='jobs.dat',status='old')

            read(12,*)text

            read(12,*,iostat=eof)text,text,text,text

            do while(eof.eq.0.and.index(text,'dyna').eq.0)
               read(12,*,iostat=eof)text,text,text,text
            end do

            close(12)

            command='rm -rf jobs.dat'

            call system(command)

            if(index(text,'dyna').gt.0)then
               dr=1
               do j=30,1,-1
                  write(timet,*)j
                  command='clear'
                  call system(command)
                  write(*,*)
                  write(*,'(A23)')'Node '//trim(adjustl(nodet))//
     &               ' Currently in Use'
                  write(*,*)
                  write(*,'(A26)')'Press Ctrl-C to Cancel Run'
                  write(*,*)
                  if(j.gt.9)then
                     write(*,'(A26)')'Trying Again in '//
     &                  trim(adjustl(timet))// ' Seconds'
                  else
                     write(*,'(A25)')'Trying Again in '//
     &                  trim(adjustl(timet))// ' Seconds'
                  end if
                  write(*,*)
                  call sleep(1)
               end do
            end if
         end if
      end do

      end do

      end subroutine
***********************************************************
      subroutine getpath(path)

      implicit none

      character*500 path
      character*100 command

      command='pwd -P > path.dat'

      call system(command)

      open(unit=12,file='path.dat',status='old')

      read(12,'(A500)')path

      command='rm -rf path.dat'

      call system(command)

      end subroutine
***********************************************************
      subroutine appfile(nodes,version,infmak,memory,path,restart)

      implicit none

      character*500 path
      character*100 fmt
      character*100 mem

      integer nodes(16)
      integer version
      integer infmak
      integer memory
      integer nnodes
      integer i
      integer length
      integer numproc
      integer restart
      integer pwrote

      open(unit=12,file='appfile',status='unknown')

      write(12,'(A54)',advance='no')'mpirun -r ssh -genv I_MPI_DYNAMIC_'
     &             //'CONNECTION=0 -hosts '

      nnodes=0
      
      do i=5,12
         if(nodes(i).eq.1)then
            nnodes=nnodes+1
            if(nnodes.gt.1)write(12,'(A1)',advance='no')','
            if(i.lt.10)then
               write(12,'(A3)',advance='no')'n00'
            else
               write(12,'(A2)',advance='no')'n0'
            end if
            if(i.lt.10)then
               write(12,'(I1)',advance='no')i
            else
               write(12,'(I2)',advance='no')i
            end if
         end if
      end do

      write(12,'(A13)',advance='no')' -ppn 32 -np '
      if(nnodes*32.lt.100)then
         write(12,'(I2)',advance='no')nnodes*32
      else
         write(12,'(I3)',advance='no')nnodes*32
      end if

      pwrote=0

      if(version.eq.12)then
         write(12,'(A35)',advance='no')' /home/dmalechuk/'//
     &                                 'LSTC/USRMAT/11_1s/'
         pwrote=1
      end if

      if(version.eq.25)then
         write(12,'(A35)',advance='no')' /home/dmalechuk/'//
     &                                 'LSTC/USRMAT/11_1d/'
         pwrote=1
      end if

      if(version.eq.14)then
         write(12,'(A35)',advance='no')' /home/dmalechuk/'//
     &                                 'LSTC/USRMAT/12_0s/'
         pwrote=1
      end if

      if(version.eq.26)then
         write(12,'(A35)',advance='no')' /home/dmalechuk/'//
     &                                 'LSTC/USRMAT/12_0d/'
         pwrote=1
      end if

      if(version.eq.27)then
         write(12,'(A35)',advance='no')' /home/dmalechuk/'//
     &                                 'LSTC/USRMAT/11_2d/'
         pwrote=1
      end if

      if(version.eq.28)then
         write(12,'(A35)',advance='no')' /home/dmalechuk/'//
     &                                 'LSTC/USRMAT/14_0d/'
         pwrote=1
      end if

      if(version.eq.29)then
         write(12,'(A35)',advance='no')' /home/dmalechuk/'//
     &                                 'LSTC/USRMAT/13_1d/'
         pwrote=1
      end if

      if(version.eq.30)then
         write(12,'(A35)',advance='no')' /home/dmalechuk/'//
     &                                 'LSTC/USRMAT/13_1s/'
         pwrote=1
      end if

      if(version.eq.31)then
         write(12,'(A35)',advance='no')' /home/dmalechuk/'//
     &                                 'LSTC/USRMAT/14_0s/'
         pwrote=1
      end if

      if(version.eq.11.or.version.eq.13)then
         write(12,'(A26)',advance='no')' /home/dmalechuk/LSTC/MPP/'
         pwrote=1
      end if

      if(version.eq.15)then
         write(12,'(A26)',advance='no')' /home/dmalechuk/LSTC/MPP/'
         pwrote=1
      end if

      if(version.eq.16)then
         write(12,'(A26)',advance='no')' /home/dmalechuk/LSTC/MPP/'
         pwrote=1
      end if

      if(version.eq.17)then
         write(12,'(A26)',advance='no')' /home/dmalechuk/LSTC/MPP/'
         pwrote=1
      end if

      if(version.eq.18)then
         write(12,'(A26)',advance='no')' /home/dmalechuk/LSTC/MPP/'
         pwrote=1
      end if

      if(version.eq.19)then
         write(12,'(A26)',advance='no')' /home/dmalechuk/LSTC/MPP/'
         pwrote=1
      end if

      if(version.eq.20)then
         write(12,'(A26)',advance='no')' /home/dmalechuk/LSTC/MPP/'
         pwrote=1
      end if

      if(version.eq.21)then
         write(12,'(A26)',advance='no')' /home/dmalechuk/LSTC/MPP/'
         pwrote=1
      end if

      if(version.eq.22)then
         write(12,'(A26)',advance='no')' /home/dmalechuk/LSTC/MPP/'
         pwrote=1
      end if

      if(version.eq.23)then
         write(12,'(A26)',advance='no')' /home/dmalechuk/LSTC/MPP/'
         pwrote=1
      end if

      if(version.eq.24)then
         write(12,'(A26)',advance='no')' /home/dmalechuk/LSTC/MPP/'
         pwrote=1
      end if

      if(version.eq.32)then
         write(12,'(A26)',advance='no')' /home/dmalechuk/LSTC/MPP/'
         pwrote=1
      end if

      if(version.eq.33)then
         write(12,'(A26)',advance='no')' /home/dmalechuk/LSTC/MPP/'
         pwrote=1
      end if

      if(version.eq.34)then
         write(12,'(A26)',advance='no')' /home/dmalechuk/LSTC/MPP/'
         pwrote=1
      end if

      if(version.eq.35)then
         write(12,'(A26)',advance='no')' /home/dmalechuk/LSTC/MPP/'
         pwrote=1
      end if

      if(version.eq.36)then
         write(12,'(A26)',advance='no')' /home/dmalechuk/LSTC/MPP/'
         pwrote=1
      end if

      if(version.eq.37)then
         write(12,'(A26)',advance='no')' /home/dmalechuk/LSTC/MPP/'
         pwrote=1
      end if

      if(version.eq.38)then
         write(12,'(A26)',advance='no')' /home/dmalechuk/LSTC/MPP/'
         pwrote=1
      end if

      if(version.eq.39)then
         write(12,'(A26)',advance='no')' /home/dmalechuk/LSTC/MPP/'
         pwrote=1
      end if


      if(pwrote.eq.0)then
         write(12,'(A17)',advance='no')' /opt/lsdyna/bin/'
      end if

c Version 10.10

      if(version.eq.1)then
         write(12,'(A69)',advance='no')'ls-dyna_mpp_s_r10_1_'
     &                 //'123355_x64_centos65_ifort160_avx2_intelmpi-'
     &                 //'413 i='
      end if

      if(version.eq.2)then
         write(12,'(A69)',advance='no')'ls-dyna_mpp_d_r10_1_'
     &                 //'123355_x64_centos65_ifort160_avx2_intelmpi-'
     &                 //'413 i='
      end if

c Version 11.00

      if(version.eq.3)then
         write(12,'(A64)',advance='no')'ls-dyna_mpp_s_r11_0_'
     &                 //'0_x64_centos65_ifort160_avx2_intelmpi-'
     &                 //'413 i='
      end if

      if(version.eq.4)then
         write(12,'(A64)',advance='no')'ls-dyna_mpp_d_r11_0_'
     &                 //'0_x64_centos65_ifort160_avx2_intelmpi-'
     &                 //'413 i='
      end if

c Version 11.1.0

      if(version.eq.5)then
         write(12,'(A65)',advance='no')'ls-dyna_mpp_s_R11_1_'
     &                 //'0_x64_centos65_ifort160_avx2_intelmpi-'
     &                 //'2018 i='
      end if

      if(version.eq.6)then
         write(12,'(A65)',advance='no')'ls-dyna_mpp_d_R11_1_'
     &                 //'0_x64_centos65_ifort160_avx2_intelmpi-'
     &                 //'2018 i='
      end if

c Version 9.1

      if(version.eq.7)then
         write(12,'(A68)',advance='no')'ls-dyna_mpp_s_r9_1_'
     &                 //'113698_x64_redhat54_ifort131_avx2_intelmpi-'
     &                 //'413 i='
      end if

      if(version.eq.8)then
         write(12,'(A68)',advance='no')'ls-dyna_mpp_d_r9_1_'
     &                 //'113698_x64_redhat54_ifort131_avx2_intelmpi-'
     &                 //'413 i='
      end if

c Version 10.2

      if(version.eq.9)then
         write(12,'(A65)',advance='no')'ls-dyna_mpp_s_R10_2_0'
     &                 //'_x64_centos65_ifort160_avx2_intelmpi-'
     &                 //'2018 i='
      end if

      if(version.eq.10)then
         write(12,'(A65)',advance='no')'ls-dyna_mpp_d_R10_2_0'
     &                 //'_x64_centos65_ifort160_avx2_intelmpi-'
     &                 //'2018 i='
      end if

c Version 10.1.0 User

      if(version.eq.11)then
         write(12,'(A78)',advance='no')'ls-dyna_mpp_s_r10_1_'
     &                 //'123355_x64_centos65_ifort160_avx2_intelmpi-'
     &                 //'413_sharelib i='
      end if

c Version 11.1.0 User

      if(version.eq.12)then
         write(12,'(A74)',advance='no')'ls-dyna_mpp_s_R11_1_'
     &                 //'0_x64_centos65_ifort160_avx2_intelmpi-'
     &                 //'2018_sharelib i='
      end if

      if(version.eq.25)then
         write(12,'(A74)',advance='no')'ls-dyna_mpp_d_R11_1_'
     &                 //'0_x64_centos65_ifort160_avx2_intelmpi-'
     &                 //'2018_sharelib i='
      end if

c Version 11.2.2

      if(version.eq.15)then
         write(12,'(A78)',advance='no')'ls-dyna_mpp_s_R11_2_'
     &                 //'2_x64_centos610_ifort160_avx2_intelmpi-'
     &                 //'2018 plabels=yes i='
      end if

      if(version.eq.22)then
         write(12,'(A80)',advance='no')'ls-dyna_mpp_d_R11_2_'
     &                 //'2_x64_centos610_ifort160_avx512_intelmpi-'
     &                 //'2018 plabels=yes i='
      end if

c Version 12.0.0

      if(version.eq.13)then
         write(12,'(A79)',advance='no')'ls-dyna_mpp_s_R12_0_'
     &                 //'0_x64_centos65_ifort180_avx512_intelmpi-'
     &                 //'2018 plabels=yes i='
      end if

c Version 12.0.0 User
      if(version.eq.14)then
         write(12,'(A86)',advance='no')'ls-dyna_mpp_s_R12_0_'
     &                 //'0_x64_centos65_ifort160_avx2_intelmpi-'
     &                 //'2018_sharelib plabels=yes i='
      end if

      if(version.eq.26)then
         write(12,'(A86)',advance='no')'ls-dyna_mpp_d_R12_0_'
     &                 //'0_x64_centos65_ifort160_avx2_intelmpi-'
     &                 //'2018_sharelib plabels=yes i='
      end if

c Version 12.1.0

      if(version.eq.17)then
         write(12,'(A79)',advance='no')'ls-dyna_mpp_s_R12_1_'
     &                 //'0_x64_centos78_ifort160_avx512_intelmpi-'
     &                 //'2018 plabels=yes i='
      end if

      if(version.eq.18)then
         write(12,'(A79)',advance='no')'ls-dyna_mpp_d_R12_1_'
     &                 //'0_x64_centos78_ifort160_avx512_intelmpi-'
     &                 //'2018 plabels=yes i='
      end if

c Version 11.2.0 User
      if(version.eq.27)then
         write(12,'(A87)',advance='no')'ls-dyna_mpp_d_R11_2_'
     &                 //'2_x64_centos610_ifort160_avx2_intelmpi-'
     &                 //'2018_sharelib plabels=yes i='
      end if

c Version 13.0.0 User

      if(version.eq.16)then
         write(12,'(A80)',advance='no')'ls-dyna_mpp_s_R13_0_'
     &                 //'0_x64_centos610_ifort190_avx512_intelmpi-'
     &                 //'2018 plabels=yes i='
      end if

c Version 14.0.0s

      if(version.eq.19)then
         write(12,'(A79)',advance='no')'ls-dyna_mpp_s_F14_0_'
     &                 //'0_x64_centos79_ifort190_avx512_intelmpi-'
     &                 //'2018 plabels=yes i='
      end if

c Version 14.0.0 d

      if(version.eq.21)then
         write(12,'(A79)',advance='no')'ls-dyna_mpp_d_F14_0_'
     &                 //'0_x64_centos79_ifort190_avx512_intelmpi-'
     &                 //'2018 plabels=yes i='
      end if

c Version 13.1.0 

      if(version.eq.20)then
         write(12,'(A79)',advance='no')'ls-dyna_mpp_s_R13_1_'
     &                 //'0_x64_centos78_ifort190_avx512_intelmpi-'
     &                 //'2018 plabels=yes i='
      end if

c Version 13.1.1 

      if(version.eq.23)then
         write(12,'(A79)',advance='no')'ls-dyna_mpp_s_R13_1_'
     &                 //'1_x64_centos78_ifort190_avx512_intelmpi-'
     &                 //'2018 plabels=yes i='
      end if

      if(version.eq.24)then
         write(12,'(A79)',advance='no')'ls-dyna_mpp_d_R13_1_'
     &                 //'1_x64_centos78_ifort190_avx512_intelmpi-'
     &                 //'2018 plabels=yes i='
      end if

c Version 14.0.0 User
      if(version.eq.31)then
         write(12,'(A86)',advance='no')'ls-dyna_mpp_s_R14_0_'
     &                 //'0_x64_centos78_ifort190_avx2_intelmpi-'
     &                 //'2018_sharelib plabels=yes i='
      end if

      if(version.eq.28)then
         write(12,'(A86)',advance='no')'ls-dyna_mpp_d_R14_0_'
     &                 //'0_x64_centos78_ifort190_avx2_intelmpi-'
     &                 //'2018_sharelib plabels=yes i='
      end if


c Version 13.1.1 User
      if(version.eq.29)then
         write(12,'(A86)',advance='no')'ls-dyna_mpp_d_R13_1_'
     &                 //'1_x64_centos78_ifort190_avx2_intelmpi-'
     &                 //'2018_sharelib plabels=yes i='
      end if

      if(version.eq.30)then
         write(12,'(A86)',advance='no')'ls-dyna_mpp_s_R13_1_'
     &                 //'1_x64_centos78_ifort190_avx2_intelmpi-'
     &                 //'2018_sharelib plabels=yes i='
      end if

c Version 14.1.0s

      if(version.eq.32)then
         write(12,'(A79)',advance='no')'ls-dyna_mpp_s_R14_1_'
     &                 //'0_x64_centos79_ifort190_avx512_intelmpi-'
     &                 //'2018 plabels=yes i='
      end if

c Version 14.1.0d

      if(version.eq.34)then
         write(12,'(A79)',advance='no')'ls-dyna_mpp_d_R14_1_'
     &                 //'0_x64_centos79_ifort190_avx512_intelmpi-'
     &                 //'2018 plabels=yes i='
      end if

c Version 14.2.0s

      if(version.eq.36)then
         write(12,'(A79)',advance='no')'ls-dyna_mpp_s_R14_2_'
     &                 //'0_x64_centos79_ifort190_avx512_intelmpi-'
     &                 //'2018 plabels=yes i='
      end if


c Version 14.2.0d

      if(version.eq.37)then
         write(12,'(A79)',advance='no')'ls-dyna_mpp_d_R14_2_'
     &                 //'0_x64_centos79_ifort190_avx512_intelmpi-'
     &                 //'2018 plabels=yes i='
      end if

c Version 15.0.2s

      if(version.eq.33)then
         write(12,'(A79)',advance='no')'ls-dyna_mpp_s_R15_0_'
     &                 //'2_x64_centos79_ifort190_avx512_intelmpi-'
     &                 //'2018 plabels=yes i='
      end if

c Version 15.0.2d

      if(version.eq.35)then
         write(12,'(A79)',advance='no')'ls-dyna_mpp_d_R15_0_'
     &                 //'2_x64_centos79_ifort190_avx512_intelmpi-'
     &                 //'2018 plabels=yes i='
      end if

c Version 16.1.0s

      if(version.eq.38)then
         write(12,'(A79)',advance='no')'ls-dyna_mpp_s_R16_1_'
     &                 //'0_x64_centos79_ifort190_avx512_intelmpi-'
     &                 //'2018 plabels=yes i='
      end if

c Version 16.1.0d

      if(version.eq.39)then
         write(12,'(A79)',advance='no')'ls-dyna_mpp_d_R16_1_'
     &                 //'0_x64_centos79_ifort190_avx512_intelmpi-'
     &                 //'2018 plabels=yes i='
      end if


      length=len(trim(adjustl(path)))
      write(fmt,*)length
      fmt='(A'//trim(adjustl(fmt))//')'
      write(12,fmt,advance='no')path(1:length)
      write(12,'(A7)',advance='no')'/dyn.k '
      if(infmak.eq.1)then
         write(12,'(A9)',advance='no')'l=infmak '
      end if
      if(restart.eq.1)then
         write(12,'(A11)',advance='no')'r=d3dump01 '
      end if
      write(12,'(A7)',advance='no')'memory='
      write(mem,*)memory
      mem=trim(adjustl(mem))
      length=len(trim(adjustl(mem)))
      write(fmt,*)length
      fmt='(A'//trim(adjustl(fmt))//')'
      write(12,fmt,advance='no')mem(1:length)
      write(12,'(A2)',advance='no')'M '
      write(12,'(A8)',advance='no')'memory2='
      write(mem,*)int(memory)
      mem=trim(adjustl(mem))
      length=len(trim(adjustl(mem)))
      write(fmt,*)length
      fmt='(A'//trim(adjustl(fmt))//')'
      write(12,fmt,advance='no')mem(1:length)
      write(12,'(A1)')'M'

      close(12)

      end subroutine
***********************************************************
      subroutine run()

      implicit none

      character*1000 command
      character*100 clength
      integer length
      integer i

      open(unit=12,file='appfile',status='old')

      read(12,'(A500)')command

      close(12)

      length=0

      do i=1,1000
         if(command(i:i).ne.' ')length=i
      end do

      write(clength,*)length
      clength='(A'//trim(adjustl(clength))//')'

      call system(command)

      end subroutine
***********************************************************
      subroutine clean_license()

      implicit none

      character*1000 command
      character*50 text
      character*20 t_pid
      character*4 node
      integer pid

c Kill ls-dyna simulation on all cores being used

      command='./kill_by_pid > /dev/null 2>&1'

      call system(command)

c
c Remove any ghost jobs from license server
c
      open(unit=12,file='kill_by_pid',status='old')

      read(12,'(A7,A4,A9)',advance='no')text,node,text


      read(12,*)pid

      close(12)

      write(t_pid,*)pid

      command='lstc_qkill '//trim(adjustl(t_pid))//'@'//node//
     &        '.cae.local'//'> /dev/null 2>&1'

      call system(command)

      end subroutine
